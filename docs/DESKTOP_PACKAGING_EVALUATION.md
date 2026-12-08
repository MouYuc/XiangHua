# 桌面应用封装前技术评估

更新时间：2026-11-23（入口补充：2026-11-30）
状态：**路线定案：安装器 + 嵌入式 Python + pywebview 瘦壳 + 资产按需下载（不使用 Electron）。**
预览版已验收（`desktop/preview/`，真实后端 + 体检 + 模拟下载向导 + 桌面满高适配）；
签名/安装器流水线已在本机打穿（自签测试证书，`desktop/packaging/`）；
**打包入口已切瘦壳**：conf `script=app\shell.py`，旧内嵌向导壳已退役（源文件不入库）
（见 `docs/DESKTOP_SHELL_THIN_PLAN.md` §4 步骤 7 与 `DESKTOP_SHELL_UX_FINDINGS.md`）。
前提阅读：`docs/PROJECT_MEMORY.md`、`docs/REFACTOR_2026-11.md`。

---

## 0. 结论（TL;DR）

1. **可行，但不是"打个包"的量级**：当前形态是「FastAPI 本地服务 + 浏览器 SPA + 26GB 级本地重资产 + CUDA 强依赖 + 子进程训练链」。桌面化正确姿势是**安装器 + 瘦启动壳 + 资产按需下载**三段式，而不是把一切塞进单文件。
2. **推荐壳**：优先 **pywebview**（与现有 venv 同生态、零新工具链、Windows 走 Edge WebView2），备选 **Tauri 2**。**首期不碰 PyInstaller/Nuitka 冻结**——训练子进程（`sys.executable` 跑 GPT-SoVITS 脚本）与进程内引擎 import 会被冻结布局打断。
3. **打包前有 5 个阻塞级代码改造**（见 §4 A1–A5），其中 `reference_prompt.DEFAULT_ASR_DIR` 硬编码与 ffmpeg 依赖 PATH 属于"上了桌面就必炸"的问题，其余是分发后不可维护的问题。
4. **体积必须拆分**：最小可跑合成链 ≈ **15.6GB**，全功能（含训练 + 音色转换）≈ **26GB**。安装器本体应 <500MB，其余做首启资产下载器；`doctor.py` 环境检查可直接复用为向导。
5. **GPU 是产品级硬门槛**：无 NVIDIA 显卡（CUDA 12.6）的机器不可用。桌面版定位应明确为"带 NVIDIA 显卡的工作站工具"，启动即探测并给出可操作文案（`doctor.py` 已具备）。

---

## 1. 打包范围盘点（实测，2026-11-22）

### 1.1 运行形态

| 组件 | 事实 |
|---|---|
| 后端 | FastAPI + uvicorn，端口 **7860**；`backend/app.py` 工厂 + lifespan 预热 |
| 前端 | Vue 3 构建产物 `frontend/dist`（**0.3MB**），由 FastAPI 静态托管（`XIANGHUA_FRONTEND_DIST` 可指向他处） |
| 引擎 | GPT-SoVITS v2Pro，**进程内 import**（`backend/engine/tts.py` 往 `sys.path` 插引擎根），加载时 `cwd` 切到引擎根 |
| 训练 | **子进程**跑 GPT-SoVITS 脚本：`sys.executable` + `REPO_ROOT/scripts/*.py`，cwd=引擎根，经 `sitecustomize` shim 注入 gradio stub（`training.py:684 _child_env`） |
| GPU | torch 2.6.0+cu126；RTX 3070 Ti 8GB 实测可跑全链（含 whisper large-v3 + SenseVoice 并存，`whisper_cache.py` 已控显存） |
| ffmpeg | 依赖 **PATH**（`shutil.which`，winget 安装）；无 ffmpeg 时 MP3/整集拼接/媒体入库降级 |
| 模型缓存 | **全部本地**（`.guangpu_webui/models` 3.75GB），用户级 modelscope/HF 缓存为空——分发可控，好现象 |

### 1.2 体积清单（决定分发策略的核心数字）

| 资产 | 体积 | 是否必需 | 备注 |
|---|---:|---|---|
| `.venv`（240 包，含 torch cu126） | 6.58 GB | 必需 | torch cu126 占大头；有瘦身空间（§4 A8） |
| `GPT-SoVITS/GPT_SoVITS/pretrained_models` | 5.24 GB | 必需 | v2Pro 底模 |
| `.guangpu_webui/models` | 3.75 GB | 必需 | whisper-large-v3 2.88 + SenseVoiceSmall 0.87 |
| GPT/SoVITS 用户权重（v2Pro） | 3.80 GB | 按用户 | 用户资产，**不打包** |
| `custom_data`（原始录音/切片/ASR） | 2.73 GB | 用户数据 | **不打包** |
| `GPT-SoVITS/tools`（训练工具链） | 1.44 GB | 训练才需要 | 可懒下载 |
| `third_party/knn-vc`（WavLM-Large 等） | 1.24 GB | 音色转换才需要 | 可懒下载 |
| 代码（backend/frontend/scripts/tools/patches） | <0.2 GB | 必需 | |

- **精简合成包** ≈ 6.6 + 5.2 + 3.8 + ffmpeg ≈ **15.6 GB**
- **全功能**（+训练工具链 +kNN-VC +用户权重空间）≈ **26 GB**，且训练产物随使用增长
- 现存 `output/` 约 250 个历史合成目录可用 `POST /api/maintenance/prune` 清理（分发前做干净母版）

---

## 2. 封装方案对比

| 方案 | 壳体积/复杂度 | 与现状契合度 | 主要风险 | 判定 |
|---|---|---|---|---|
| **A. 安装器 + pywebview 壳**（嵌入式 Python 目录 + uvicorn 子进程 + WebView2 窗口） | 极小；无新工具链，同一 venv 生态 | ★★★★★ 后端零改动即可被壳拉起；`sys.executable` 仍是真 python，训练子进程不受影响 | 窗口能力一般（托盘/更新器需补 pystray 等） | **推荐首期** |
| B. 安装器 + Tauri 2 壳（Rust 拉起 uvicorn 子进程） | 小；引入 Rust 工具链 | ★★★★ 子进程管理/自动更新生态更好 | 团队需维护 Rust；WebView2 依赖 Win10/11 | P1 备选，需壳级更新时切换 |
| C. Electron 壳 | ~200MB 壳 + 内存高 | ★★★★ 生态最熟 | 体积/内存对"已有 26GB 资产"的产品是纯负担 | 不推荐 |
| D. PyInstaller / Nuitka 冻结单体 | 单文件分发最理想 | ★★ `sys.executable` 变 exe 自身 → 训练子进程直接失效；引擎 `sys.path` import 与 G2P 补丁文件布局全要改写 | 工程量最大、收益不确定 | **首期不碰** |
| E. 纯安装器 + 浏览器打开（无壳） | 最小 | ★★★★ 最稳、零壳风险 | 无"桌面应用感"，用户要认得 cmd | 作为 P0 过渡/兜底 |

> 共同底座（无论选哪个壳）：**程序目录（只读）与数据目录（可写）分离**、嵌入式 Python 发行版（官方 embeddable，不用 uv venv——0n 的 trampoline 事故已证明其路径内嵌不可迁移）、ffmpeg 随包。

---

## 3. 关键耦合点（grep/实测定位）

1. **仓库根推导**：`backend/infra/paths.py:17` `REPO_ROOT = Path(__file__).resolve().parents[2]`——全部 16 个路径常量由代码位置反推。打包后代码位置变了，`.guangpu_webui`/`output` 的落点也跟着变。
2. **引擎根**：`gpt_sovits_root` 可配置 + `gptsovits_env.scan_gpt_sovits_roots` 扫描发现；`config_guard` 把可写范围限制在扫描结果内（`XIANGHUA_ALLOWED_PATH_ROOTS` 可扩）。这套**可以原样复用**为安装版引擎定位机制。
3. **硬编码残留**：`backend/services/reference_prompt.py:26` `DEFAULT_ASR_DIR = parents[2] / "GPT-SoVITS" / "custom_data" / "asr"`——**忽略已配置的 `gpt_sovits_root`**，单机仓库形态恰好成立、分发形态必错（阻塞级，见 A2）。
4. **引擎源码补丁**：`patches/pinyin.patch`（G2P，运行时可应用）、mixed-language 补丁、`AR/modules/activation.py` 的 torch 2.6 MHA 导入补齐（0n，手工改文件）。引擎目录必须是**真实可写文件**，打包不能只读化；补丁应用需幂等化并在安装期执行。
5. **训练子进程契约**：`sys.executable` + `REPO_ROOT/scripts` + cwd=引擎根 + PYTHONPATH 注入 shim。嵌入式 Python 布局下此契约天然保持（方案 A/B 成立的核心理由）。
6. **网络面**：端口 7860；`request_guard` Origin 白名单写死 `localhost:5173/7860`；CORS 同。壳内访问 origin 变化时需动态化。

---

## 4. 打包前改造清单

### 阻塞级（不改则分发形态直接出错）

| # | 项 | 说明 |
|---|---|---|
| A1 | **路径根参数化 + 数据目录分离 ✅ 已完成（2026-11-23）** | `paths.py` 新增 `DATA_HOME`（`XIANGHUA_HOME`，缺省=仓库布局行为不变）；CONFIG/HISTORY/OUTPUT/TRAIN_* 全部随数据根；引擎扫描与 path_guard 允许根并入数据根；`run_whisper`/`five_language_verify` 模型库跟随 | 全量 563 passed / 4 skipped、ruff 绿；临时 HOME 冒烟：config.json 落数据根 ✓、引擎自动发现 ✓ |
| A2 | **`reference_prompt.DEFAULT_ASR_DIR` 去硬编码 ✅ 已完成（2026-11-23）** | 新增 `default_asr_dir()` 跟随已配置 `gpt_sovits_root`（timbre_refs 同法），仓库布局兜底 | 含于上 |
| A3 | **ffmpeg 随包** | 捆绑 ffmpeg/ffprobe 到安装目录，查找顺序：随包 bin → `shutil.which`。涉及 `core.save_audio`、`batch_production`、`media_sessions`、`doctor` 四处 `shutil.which` 调用点，可收敛为一个 `infra/ffmpeg.py` |
| A4 | **端口与 Origin 动态化** | 7860 被占时由壳分配端口传 env；`request_guard`/CORS 白名单接受 env 注入 |
| A5 | **引擎补丁安装期幂等应用** | pinyin/mixed-language/MHA 补丁做成"安装/首启时检测+应用+校验"，失败给可操作文案（`training.py` 已有 `apply pinyin patch` 可复用扩展） |

### 强烈建议（分发后不可维护的债务）

| # | 项 | 说明 |
|---|---|---|
| A6 | **首启环境向导** | 复用 `doctor.environment_check` + 资产下载器（底模/whisper/SenseVoice → 按需；训练 tools/kNN-VC → 首用时下载）。现有 `/api/overview` 健康面可直接当向导数据源 |
| A7 | **venv 瘦身审计** | gradio 全程靠 stub，可整裁；240 包逐包审计（`requirements.lock.txt`），目标砍 1–2GB |
| A8 | **单实例互斥** | 防双开（GPU 租约是进程级的，双进程会双占显卡直接 OOM） |
| A9 | **无卡/CPU 环境文案** | 启动探测 CUDA 不可用 → 明确告知不可用原因（GPT-SoVITS CPU 推理不可作为产品路径） |
| A10 | **母版清理** | 分发母版不携带 `output/` 历史产物、`TEMP/`、`.pytest_cache`（ACL 锁死问题需用户手动处理）、诊断用胡桃资产 |

### 打包方式决策项（非代码）

- 签名：无签名 → SmartScreen/杀软误报几乎是必然（训练子进程 + 写注册表外目录的行为放大概率）。EV 证书成本需商业侧拍板。
- 自动更新：首期建议"全量重装 + 资产下载器只更新模型"，不做增量更新器。
- 许可证：详见 §8 许可证风险清单（2026-11-22 已逐项联网核实）。

---

## 5. 风险清单

| 风险 | 等级 | 缓解 |
|---|---|---|
| 26GB 资产的分发/下载成本 | 高 | §1.2 拆分 + 资产下载器（断点续传，0n 已有 ghfast 镜像经验） |
| 引擎升级 = 重打补丁 | 高 | 补丁幂等化（A5）+ 引擎版本锁定记录在 config |
| 8GB 显存天花板（训练时 whisper+SenseVoice 并存曾推满） | 中 | `whisper_cache` 已控；向导内提示训练前关闭其他 GPU 占用 |
| Windows 环境坑（ACL 权属、WinError 5、latin-1 文件名、trampoline） | 中 | 数据目录放 `%LOCALAPPDATA%` 或用户自选盘符根；`_upload_filename` 已修文件名；**分发用官方 embeddable Python** |
| 中文/空格安装路径 | 中 | 安装器默认路径无空格 + `paths.py` 全常量化便于一次冒烟覆盖 |
| 杀软拦截训练子进程/权重下载 | 中 | 签名 + 文档白名单指引 |
| AGPL/模型许可 | 中 | §4 合规小节，分发前逐项过 |

---

## 6. 建议路线

**P0 代码改造（先做，任何壳都受益）**：A1–A5 + A8；验证 = 现有 546 后端测试 + `XIANGHUA_HOME` 指向非仓库目录的全链冒烟（合成 20 句 + 一次工作坊训练 + 一次整集导出）。

**P1 首个桌面版（选方案 A）**：官方 embeddable Python + 打包 venv → Inno/NSIS 安装器（程序目录）→ pywebview 壳（拉起 uvicorn、健康检查、开窗口）→ 首启向导（doctor + 资产下载器）。验收 = **从一台干净 Windows 10/11 机器**（无 Python、无 winget ffmpeg、无 GPU 外显存占用）装完即用。

**P2 打磨**：签名、托盘、崩溃报告、（视需要）Tauri 重构壳、模型资产增量更新。

---

## 10. 签名与安装器流水线（2026-11-23 打穿，`desktop/packaging/`）

本机工具链实测：**csc.exe ✓（.NET Framework 4）、signtool.exe ✓（Windows SDK 10.0.26100 x64）、Inno Setup 6 ✓（缺中文语言包）**。

| 件 | 说明 | 验证结果 |
|---|---|---|
| `launcher.cs` → **XiangHua.exe** | C# 启动桩（/target:winexe，可签名可加图标）：读 `xianghua.conf`（python=/script=/workdir=/home=）→ pythonw 拉起 `app\shell.py`（2026-11-30 起；此前为旧内嵌向导壳 `app_launcher_v2.py`，已退役、源文件不入库）→ 立即退出；单实例/引导/后端生命周期全在 shell.py + bootstrap 后端 | 编译 ✓；自签签名 ✓；**双击拉起全链 ✓**（pythonw + uvicorn + 桥接日志） |
| `build.ps1` | `-Mode dev`（exe+conf 指向仓库）/ `-Mode portable`（app\ 代码归位，venv 复制需 `-Runtime CopyVenv`）/ `-Sign` 接签名 | dev 模式 ✓ |
| `sign.ps1` | signtool 自动定位；SHA256 + RFC3161 时间戳；正式走 `XIANGHUA_SIGN_PFX/PASS` 环境变量；`-SelfTest` 用自签测试证书（New-SelfSignedCertificate CodeSigningCert，入 CurrentUser\My） | 自签签名+DigiCert 真实时间戳 ✓（verify 按模式分流：自签查签名/时间戳存在，正式 signtool verify /pa） |
| `installer.iss` | Inno Setup 6 骨架（{autopf} 只读程序目录；数据目录归位依赖 A1） | 编译 ✓；setup.exe 自签 ✓ |

**途中修的环境坑（记录）**：`.venv\Scripts\pythonw.exe` 是坏的 uv trampoline（0n 只救活了 python.exe）——已换原生 cpython 3.10.20 的 pythonw.exe（备份 `*.uv-trampoline.bak`），并把 vcruntime140*.dll 三件补进 `.venv\Scripts`。这再次验证：**分发必须用官方 embeddable Python，不能用 uv venv**。

### 10.1 证书决策（2026-11-23 用户拍板：**不采购、不签名**）

签名流水线（sign.ps1 + 自签测试）已打穿并保留，但**分发版不签名**。后果与缓解：

| 后果 | 缓解 |
|---|---|
| 首次运行 SmartScreen 弹「Windows 已保护你的电脑」 | 分发说明一句话：点「更多信息 → 仍要运行」（一次性） |
| 杀软可能误报（无签名 + 释放子进程行为） | 分发说明附白名单指引；收到的误报样本可提交厂商加白 |
| 无签名不显示发布者身份 | 关于页/安装说明里写明来源；B2B 试点客户量小，可逐家沟通 |
| 将来需要时 | sign.ps1 + 环境变量约定零改造可用；商业化需要门面时再买 EV/OV |

> D5 就此关闭。构建命令里的 `-Sign` 全部为可选步骤，不带即出未签名包。

### 10.2 证书落地前的硬依赖（不变）

~~P0 改造 A1（XIANGHUA_HOME 数据目录分离）……~~ **A1/A2 已完成（见 §4 表格更新）**。

### 10.3 首启引导 v2：瘦身包 + 开机下载（2026-11-23 实现并冒烟，用户拍板"不随包环境"）

**分发形态定案**：安装包/便携目录只带 **XiangHua.exe + app\ 代码 + 裸 embeddable Python 3.10.11 + 壳依赖（pywebview 栈约 25MB）+ uv + conf**，约 **100MB 级**；运行环境与资产首次开启时在向导内下载（断点续传）：

| 引导项 | 方式 | 落点/生效 |
|---|---|---|
| 运行环境 | uv pip install torch==2.6.0+cu126（官方 PyTorch 源）→ requirements.txt（清华镜像，败退官方源） | runtime\Lib\site-packages |
| ffmpeg | BtbN win64 构建 zip，ghfast 镜像优先（~90MB），解压成员 → `<root>\bin` | launcher PATH 注入 + 后端重启生效（A3 轻量实现：launcher.cs / shell.py 经 `bootstrap_app.backend_env` 双侧注入） |
| Whisper large-v3 / SenseVoiceSmall | hf-mirror 直下（Range 断点续传，镜像降级），文件结构与 backend 解析逻辑逐字段对齐 | `<home>\.guangpu_webui\models\models\…` |
| 引擎 GPT-SoVITS | v1 = 手动放置指引（`<home>\GPT-SoVITS` 或设置页选择根目录）；自动下载在资产下载器 v2 | 引擎扫描已支持数据根（A1） |
| 用户权重缺失回落 | `default_config` 新增：默认权重文件不存在时回落官方底模（s1v3.ckpt + v2Pro s2Gv2Pro.pth）——全新安装零样本开箱可合成 | 冒烟验证：便携 fresh home 体检 9 行全 ok（参考音 warn 为全新无声线预期态） |

**冒烟记录（本机真机）**：瘦身 stage → XiangHua.exe → 向导 → 引导装环境（uv 缓存加速）→ 后端自动拉起 → `/api/overview` 9 秒内 200 → 体检 9 行（含 CUDA、junction 引擎、回落底模）✓。途中修复：staged runtime 缺 pywebview/typing_extensions（壳依赖入 build 配方）、缺 `tools` 包（backend import 依赖仓库顶层 tools/，已入 stage）、引导完成后的 deps 记忆化陈旧 bug、ghfast 对 uv 下载 403（改 PyPI 装 uv，PyPI 轮子自带 uv.exe）。

### 10.6 R1 真网验证完成（2026-11-25）：模型/ffmpeg 下载链 + 引擎 ModelScope 下载全通过

- **引擎下载端到端真跑**：`Piyuanc/XiangHua-Engine`（294 文件 / 6.67GB）→ 下载器真拉 → **0 缺失 / 0 大小不符**（7.55GB 完整落位，抽查 s1v3.ckpt / s2Gv2Pro.pth 逐字节一致）；含跨天中断续传（130 文件跳过重进）与网络故障恢复。
- **过程中修复的下载器真 bug**：① 大文件涓流卡死（`read(8MB)` 凑满整块语义 → 改 `read1`）；② 引擎逐文件 3 次断点重试；③ 目录占位 blob 404 容错；④ 已就绪判定兼容平铺/snapshots 双结构。
- **仓库清理**：21 个运行无关文件（906MB 孤儿权重、Colab/webui/api/Docker/docs/.github 等）经 `modelscope_hub` API 删除，仓库终态 294 文件 / 6.67GB = GPT_SoVITS/ + tools/ + 许可与元文件；下载器同款 skip-list 双保险。
- **安装包**：22.6MB（含图标、AGPL LICENSE 随附、per-user 安装）。**后续口径**：1.0.5 起
  wheelhouse 随包 + 壳依赖隔离后为 87.1MB（见 `DESKTOP_SHELL_UX_FINDINGS.md` 产物清单），
  本节 22.6MB 指不含 wheelhouse 的瘦身集。
- **验证环境资产**：完整引擎副本留在 `TEMP\engine_dl_test\`（可删）。

**剩余（仅 1 项代码外工作）**：R4 干净虚拟机验收（§9.3 清单：装包→首启引导→20 句回归→一次训练→整集导出→卸载残留）——需要一台干净 Win10/11 虚拟机或旧电脑。

### 10.4 安装器 v1（2026-11-23 完成）

- `installer.iss` 改瘦身集：XiangHua.exe + conf + app\* + runtime\*（裸 Python + 壳依赖 + uv），**22.6MB**（不含 wheelhouse；1.0.5 含 wheelhouse 为 87.1MB，见 §10.6 注）；`PrivilegesRequired=lowest` per-user 安装（{autopf} → %LOCALAPPDATA%\Programs），无需管理员。
- `launcher.cs` 数据根默认值策略：conf **未写 home** → `%LOCALAPPDATA%\XiangHua`（安装形态）；conf 写 `home=`（空）→ 仓库布局（dev 形态）；写 `home=<path>` → 指定数据根（便携形态）。
- 数据目录在卸载时保留（引擎/模型/声线卡属用户资产）。

### 10.5 引擎获取：ModelScope 托管（2026-11-23 用户拍板，国内网络优先）

- 载荷已就绪：`build\engine_payload\GPT-SoVITS`——本机**已打补丁**引擎（广普 G2P/MHA/mixed-language）+ 全套底模 + 训练工具链，剔除 custom_data/用户权重，**7.56GB / 326 文件**，清单 `engine_manifest.json`。
- 上传：`upload_engine_modelscope.ps1`（用户本人 ModelScope 账号 + token，CLI 断点续传，一次跑完）。
- 用户侧：conf `engine_repo=<空间>/xianghua-engine` 后，向导「引擎」行变成自动下载项——文件清单走 ModelScope API（Recursive），逐文件 Range 续传，落点 `<数据根>\GPT-SoVITS\`；已实现并过 API 解析冒烟（`_ms_api` 对公共仓解析 ✓）。
- 资产"已就绪"判定与 backend 解析同构（平铺/snapshots 双结构均认），冒烟：whisper/SenseVoice 经 junction 判定 present ✓。

---

## 7. 本次评估未做的事（更新于 2026-11-23）

- 嵌入式 Python + 离线 wheelhouse 的正式组装、干净虚拟机验收未做（§9.2/§9.3）。
- 正式证书未采购（§10.1 清单就绪，环境变量约定已定）。
- P0-A1/A2/A3/A5 代码改造未开始。
- 壳 spike 已完成（desktop/preview），"未改动任何代码"的旧表述由 §10 的流水线验证取代。

---

## 8. 许可证风险清单（逐项核实，2026-11-22）

核实方式：本地 LICENSE 文件 + ModelScope/HF 模型卡 API（HF 直连失败，经 hf-mirror.com 镜像读取）。

### 8.1 绿：可随包分发（保留版权声明即可）

| 组件 | 许可 | 来源核实 |
|---|---|---|
| 本仓代码 | AGPL-3.0（见 8.2 特述） | `LICENSE` |
| GPT-SoVITS 代码（引擎 + WebUI 工具链） | MIT © 2024 RVC-Boss | `GPT-SoVITS/LICENSE` |
| GPT-SoVITS 官方底模（s1v3.ckpt、v2Pro/s2Gv2Pro、v2/v3/v4/v5、sv/pretrained_eres2netv2w24s4ep4.ckpt） | MIT | HF `lj1995/GPT-SoVITS` 模型卡 `license: mit` |
| chinese-hubert-base | MIT | HF 模型卡 `license: mit` |
| chinese-roberta-wwm-ext-large | Apache-2.0 | HF 模型卡 `license: apache-2.0` |
| BigVGAN v2（24khz_100band_256x，含权重） | MIT | HF 模型卡 `license: mit` |
| faster-whisper-large-v3 | MIT | HF 模型卡 `license: mit` |
| SenseVoiceSmall | Apache-2.0 | ModelScope 模型卡 `License: Apache License 2.0` |
| ERes2NetV2 sv（w24s4ep4，上游权重） | Apache-2.0 | ModelScope 模型卡 `License: Apache License 2.0` |
| kNN-VC 代码 | MIT © 2023 Stellenbosch University | `third_party/knn-vc/LICENSE` |

> 结论：**合成主链（引擎 + 底模 + 读回 + 门禁）全部 MIT/Apache-2.0，可随桌面版分发**。GPT-SoVITS 源码级补丁（pinyin/MHA/mixed-language）在 MIT 下合法，无开源义务，保留其版权声明即可。

### 8.2 黄：本仓自身 AGPL-3.0（结构性决策，不是模型问题）

- 桌面分发二进制 = 分发 → 义务是**随附或书面提供对应源码**（AGPL §13）。桌面形态不触发网络条款（§13 针对网络交互服务），义务比 SaaS 轻得多。
- **用户本人是版权持有人** → 有权换许可（改 MIT、或双许可 AGPL+商业）。这是商业桌面版的正规解法，决策在用户；若保持 AGPL，桌面安装包附源码包或指向公开仓库+版本号即可合规。
- 现状"仅本机自用"阶段：不分发就几乎不触发 AGPL 实际义务。

### 8.3 黄：需署名/待核对的小项

| 组件 | 状态 | 说明 |
|---|---|---|
| fast_langdetect `lid.176.bin`（131MB） | 黄 | fastText 代码 MIT，但其预训练模型页按 **CC-BY-SA 3.0** 提供模型文件（待核对原始分发页）；CC-BY-SA 只作用于该文件，不传染代码——分发需署名，或换纯 MIT 的语言检测方案 |
| g2pw-chinese（318MB） | 黄（低） | 链路 PaddleSpeech g2pw（Apache-2.0）→ mozillazg/pypinyin-g2pW（MIT），许可宽容，署名即可；具体权重仓库许可待核对 |

### 8.4 唯一真正的模型许可缺口：WavLM-Large（音色转换链）

- HF `microsoft/wavlm-large` 模型卡**无许可标签**（cardData 无 license 字段，2026-11-22 核实）；unilm 代码是 MIT，但该权重文件的许可未声明。
- 影响：若桌面版要分发音色转换（kNN-VC）功能，需先核实 WavLM-Large.pt 的分发许可，或评估替换权重；不开音色转换则不打包该文件（1.26GB，本来就是懒下载资产，天然可隔离）。

### 8.5 与软件许可无关、但常被混淆的红线

- **训练数据/声线授权**是产品责任，不是许可证问题：上传素材必须有授权（consent_id/license_id 字段设计已就位）；无授权素材（如 0f/0n 的胡桃诊断素材）只进诊断不进产出路径。
- funasr / ctranslate2 等运行时库许可未逐项核对（均为宽松倾向，P1 打包前做一次 240 包审计时一并过）。

---

## 9. 打包准备清单（2026-11-22）

### 9.1 决策项（动手前需拍板，影响后续全部工作）

| # | 决策 | 选项与影响 |
|---|---|---|
| D1 | 壳选型 | pywebview（推荐：零新工具链）vs Tauri 2（要 Rust 工具链，换来自动更新生态） |
| D2 | 本仓许可 | 保持 AGPL+附源码 vs 改 MIT vs 双许可；影响商业分发自由度 |
| D3 | 音色转换进不进首版 | 决定 WavLM 许可缺口（§8.4）是否必须先解决 |
| D4 | 分发形态 | 安装器 vs 便携 zip（或都做：开发期便携、用户发行装器） |
| D5 | ~~签名预算~~ **已拍板（2026-11-23）：不采购、不签名** | 分发版带首启说明；sign.ps1 保留为可选工具（§10.1） |

### 9.2 构建物料（P1 前备齐）

1. **官方 Python 3.10 embeddable**（amd64 zip，对应现用 3.10.20）+ get-pip 引导；**不用 uv venv**（0n trampoline 教训）。
2. **离线 wheelhouse**：按 `requirements.lock.txt` 构建（torch cu126 wheel ~2.5GB 是大头），构建机联网一次、目标机零下载。
3. **ffmpeg 随包**：静态/共享构建一套（gyan.dev 或 BtbN），放安装目录 bin，`infra/ffmpeg.py`（A3）优先取用。
4. **壳依赖**：pywebview 直接 pip 装；选 Tauri 则装 Rust + WebView2。
5. **安装器工具**：Inno Setup 6 或 NSIS（winget 可装）。
6. **资产下载源**：底模 5.24GB / whisper 2.88GB / SenseVoice 0.87GB 的稳定镜像清单（HF-mirror、ghfast.top 镜像经验已在 0n 验证）+ 断点续传下载器；训练 tools 1.44GB、kNN-VC 1.24GB 做首用时下载。
7. **代码签名证书**（若 D5 选签）。

### 9.3 验收环境

- 一台**干净 Windows 10/11 虚拟机**：无 Python、无 winget ffmpeg、无项目残留——"装完即用"的唯一可信验收场。
- 冒烟清单：安装 → 首启向导（doctor + 资产下载）→ 20 句回归（`scripts/tts_regression.py`）→ 一次工作坊训练 → 整集导出 → 卸载后数据目录残留检查。

### 9.4 合规物料

- 第三方许可声明页（关于页 + 安装包内 licenses 目录，按 §8 清单生成）。
- AGPL 源码途径文件（若 D2 保持 AGPL）。

### 9.5 建议执行顺序

先拍板 D1–D5 → P0 代码改造（A1–A5+A8，与决策无关可先行）→ 物料齐备 → pywebview 30 分钟 spike 验证窗口/关闭行为 → 干净虚拟机全链冒烟 → 出首个安装包。

**执行进展（2026-11-23）**：D1 已定案 pywebview（预览版验收通过，Electron 正式否决）；D4 双形态维持；P1 spike 完成；
签名/安装器流水线已打穿（见 §10）；desktop/preview 还完成了桌面满高适配与全局隐藏滚动条（App.vue/base.css/WorkbenchView/HistoryView）。
