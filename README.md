# 像话 XiangHua

> **在自己电脑上跑的角色声线工作台：一段录音建声音，逐行写台词，整集带字幕交付。**

版本 1.0.0 beta · Windows 10/11（桌面安装版）· AGPL-3.0 · 全部计算在本机，不上传任何音频

![工作台：左边写台词、右边调声音，结果直接长在每一行下面](docs/images/03-workbench.png)

---

## 这是什么

像话把「做出一个能用的角色声音」拆成几件互不纠缠的事：

| 层 | 只负责 | 来自 |
|---|---|---|
| **音色层** | 声音听起来是谁 | 你的一段录音（零样本）或训练出的声线卡 |
| **发音层** | 字怎么读、多音字、专有名词 | 发音字典 + 用户词典，与录音无关 |
| **口音层** | 广普程度（关/轻/中/浓） | 独立档位，只改读音不动音色 |
| **韵律层** | 停顿时长、语速、情绪 | 参数预设与高级参数 |
| **交付层** | 逐行音频、整集音轨、SRT、分轨、溯源凭据 | 批量导出口 |

设计原则一句话：**目标音频只用来提取音色；发音由字典决定；口音和韵律各自独立。**
所以它既能「十几秒录音立刻能用」，也能「多段素材训练出更像的声线」，而不是把两者绑死在对录音质量的一次赌博上。

---

## 三种开始方式

### 方式一 · 安装包（推荐给只想用的人）

到 **[Releases](https://github.com/MouYuc/XiangHua/releases)** 下载最新的 `XiangHua-<版本>-setup.exe`（beta 版会标记为 *Pre-release*；或按文末「构建桌面安装包」自行构建）。

| 步骤 | 做什么 | 会发生什么 |
|---|---|---|
| 1 | 双击 `XiangHua-1.0.0-beta-setup.exe` | per-user 安装，**不需要管理员权限**，装到 `%LOCALAPPDATA%\Programs\XiangHua` |
| 2 | 首次启动 | 打开「首启引导页」，自动下载运行环境 / 引擎 / 模型（合计约 **12.9 GB**，**断点续传**，可随时关掉，下次接着下） |
| 3 | 进度走完点「进入像话」 | 进入工作台。引擎与模型、你的声音数据都在 `%LOCALAPPDATA%\XiangHua`，与安装目录分离 |

安装包只有 **88.7 MB**（只带壳和代码，不含模型）。卸载时会弹出勾选窗，可按需清理：
☑ 引擎与模型（默认勾选）· ☐ 我的声音数据（不可恢复）· ☐ 配置与输出；**取消勾选窗 = 取消卸载**，静默卸载不碰数据。

### 方式二 · 从源码运行（开发者 / 想改的人）

```powershell
# Windows
.\setup.ps1                                    # 克隆并锁定 GPT-SoVITS、建 .venv、装依赖、打发音补丁、下底模
& .venv\Scripts\python.exe tools\webui.py      # 浏览器打开 http://127.0.0.1:7860
```

```bash
# Linux / macOS
bash setup.sh
.venv/bin/python tools/webui.py
```

`setup.ps1` 会把 GPT-SoVITS 固定到补丁对应的 commit，避免上游更新让发音补丁失效；
已有引擎的话用 `-GPT_SOVITS_ROOT D:\GPT-SoVITS` 指定即可。

### 方式三 · 命令行批量合成

```powershell
& .venv\Scripts\python.exe scripts\local_tts.py examples\台词示例_普通话输入.txt out\
```

台词文件 UTF-8、一行一句、`#` 开头为注释；模型 / 参考音 / 口音 / 采样参数都可用环境变量覆盖（见下）。

---

## 界面导览

只有三个目的地，其余都是弹窗 —— 这是刻意的：**主要工作就一条路**。

![声音库：声线卡与三种新建声音的来源](docs/images/05-voices.png)

| 位置 | 做什么 |
|---|---|
| **工作台** | 一行一句写台词 → `Ctrl+Enter` 生成 → 结果长在每行下面（试听 / 下载 / 单句重生成），右侧检查器调声音与参数，改动自动保存 |
| **声音库** | 全部可用声音：声线卡（带版本号，可停用/恢复/删除）、新建声音（三种来源）、声音工作坊（多人素材五步训练） |
| **记录** | 最近 200 条合成记录，按日期分组，带时长，可搜索、回听、下载；文件被清理过的条目保留但显示「文件缺失」 |
| 顶栏 · 任务 | 合成 / 建档 / 素材分析 / 训练全部后台任务的进度与取消 |
| 顶栏 · 搜索 | 命令面板：搜操作、搜声音、直接跳转（`Ctrl/⌘+K` 随时唤起，同键关闭） |
| 顶栏 · 齿轮 | 设置：引擎与模型、环境检测、发音词典、主题、释放显存 |

---

## 能做什么

| 能力 | 说明 | 入口 |
|---|---|---|
| **零样本建声音** | 上传一段十几秒的自然说话录音，自动切片 → 质检 → 转写 → 选参考片段，立刻可合成 | 声音库 → 新建声音 |
| **少样本训练** | 多人素材自动分清谁在何时说话，挑出目标说话人后走「特征 → 韵律模型 → 音色模型」五步训练 | 声音库 → 声音工作坊 |
| **逐行合成** | 每行独立状态、独立重生成、独立试听下载；支持 `<zh>/<yue>/<en>/<ja>/<ko>` 混语标记 | 工作台 |
| **口音四档** | 关 / 轻 / 中 / 浓，只改读音不动音色；「目的、的确」等固定搭配始终受保护 | 检查器 |
| **用户发音词典** | 「原词 → 读法」纠正多音字与专名（如 重创 → 虫创），只改引擎读音不改字幕 | 设置 |
| **参数预设** | 清晰优先 / 表现力优先 两套；语速、句间停顿、采样温度、扩散步数可精调 | 检查器 |
| **整集交付** | 一键导出整集音轨 + `episode.srt` 累计时间轴（带角色前缀） | 工作台 → 导出整集 |
| **多角色对话** | `名字：台词` 剧本 → 角色绑声线卡 → 逐句合成，单句失败不中断，导出含每角色分轨 | `/api/dialogue/*` |
| **溯源凭据** | 每条输出旁写 HMAC-SHA256 签名的 `.provenance.json`（文件哈希、文本哈希、license/consent、声线卡版本），`POST /api/provenance/verify` 校验（暂无前端入口） | 自动写入 `output/` |
| **任务中心与恢复** | 任务落盘，重启后仍可见；中断的任务被正确标为失败而不是永久「进行中」 | 顶栏 → 任务 |
| **多租户 API Key** | `/v1` 按 Key 鉴权，独立日配额与每分钟限速，按字符计量 | `/api/api-keys` |

---

## 使用手册

完整的逐屏图文手册（安装 → 首启 → 建声音 → 合成 → 导出 → 设置 → 排错）在这里：

**➡️ [docs/USER_MANUAL.md](docs/USER_MANUAL.md)**

---

## 常见问题

**Q：打开应用要等多久？**
引擎预热在后台进行，约 30–40 秒后全链就绪（界面会显示「引擎预热中」）；就绪后点生成一般几秒出声。首次启动还要下载约 12.9 GB，取决于网速。

**Q：第一次点「生成」为什么特别慢？**
读回判定用的 SenseVoiceSmall 模型也是懒加载的，现已随引擎一起预热。若长时间无响应，看顶栏「任务」的中心状态或设置里「环境检测」的结论。

**Q：混语句里带英文时报错找不到 NLTK 资源？**
已修：混语英文需要 NLTK 的英文词性标注资源，程序会按「已存在 → 安装包内置副本 → 网络兜底」的顺序自动补齐到数据根，离线也能用。

**Q：磁盘占了多少？怎么清？**
安装形态下：引擎与模型约 12.9 GB 在 `%LOCALAPPDATA%\XiangHua`，合成产物在 `output/`。清理有两条路：卸载勾选窗，或 `GET /api/maintenance/retention` 先看再 `POST /api/maintenance/prune?apply=true` 真删。

**Q：能不能不开桌面应用，直接用浏览器？**
可以。源码方式下 `tools/webui.py` 起的就是同一个 WebUI（`127.0.0.1:7860`，`/docs` 有交互式 API 文档）。桌面版额外做了一件事：每次启动随机生成一次性 token 绑定浏览器会话，防其他本机程序打接口。

**Q：声音不像 / 听不清怎么办？**
先分清两个指标：**可懂度**（读回 CER）和**相似度**（说话人向量 SECS）。听不清通常是参考音电平太低或素材有噪，换更干净的片段最有效；不像则往「声音工作坊」训练走。两件事不要指望一次调参同时解决。

---

## 开发者

### 构建桌面安装包

前置：Windows + .NET Framework 4（`csc.exe`）+ [Inno Setup 6](https://jrsoftware.org/isinfo.php) + `uv`（或在 `build\portable\runtime` 里）+ 已构建的前端产物。

```powershell
cd frontend; npm run build; cd ..            # 前端产物 frontend\dist
pwsh -File desktop\packaging\build_installer.ps1 -Version "1.0.0 beta"
# 产物：desktop\packaging\build\installer\XiangHua-1.0.0-beta-setup.exe（约 88.7 MB）
```

- 安装集是**干净 stage**：裸 embeddable Python + 壳依赖（`shell_libs` 与后端 site-packages 隔离，避免 pydantic_core DLL 锁死），**不带 torch/模型**，其余首启下载；
- `desktop\packaging\build.ps1` 是 dev / portable 布局（本机体验用），`sign.ps1` 做签名（当前不采购证书，未签名分发）；
- 构建细节、风险与许可清单见 [桌面封装评估](docs/DESKTOP_PACKAGING_EVALUATION.md)、[瘦壳重构方案](docs/DESKTOP_SHELL_THIN_PLAN.md)、[壳 UX 冒烟记录](docs/DESKTOP_SHELL_UX_FINDINGS.md)。

### 测试与 CI

| 套件 | 命令 | 当前结果 |
|---|---|---|
| 后端 | `.venv\Scripts\python.exe -m pytest backend/tests -q` | **698 passed / 5 skipped**（+44 subtests），约 60 秒 |
| 静态检查 | `.venv\Scripts\python.exe -m ruff check backend tools scripts` | 全绿 |
| 前端 | `cd frontend; npm test` | **101 passed**（vitest） |
| 前端类型与构建 | `npm run build`（内含 `vue-tsc --noEmit`） | 通过 |
| 桌面壳 | `.venv\Scripts\python.exe -m pytest desktop/shell/tests -q` | **68 passed** |
| 真实推理冒烟 | `$env:XIANGHUA_GPU_TESTS=1; python -m pytest backend/tests/test_gpu_smoke.py -v` | 默认跳过，需真卡 |

CI 见 [`.github/workflows/ci.yml`](.github/workflows/ci.yml)：`lint` / `backend` / `frontend`（含 bootstrap 入口隔离守卫）/ `desktop-shell` 四个 job。
测试进程会把 `XIANGHUA_HOME` 指到临时目录，跑完整套不会写你的真实数据根。

### 架构与代码组织

```text
domain → services → api → app          # 单向依赖，禁止反向
infra                                  # 被所有层使用：原子写/JSON 存储/日志/ID/路径/GPU 租约
```

三条硬规矩，违反会重新引入已经修掉的真实故障：

1. **任何模块都不许自己写 JSON 文件**，一律走 `infra.jsonstore`（带锁 + 原子写 + 损坏隔离）；
2. **GPU 只有一把进程级租约**（合成 / 模型加载 / 媒体分析 / 建档 / 音色转换 / 训练共用），拿不到就排队或报 `GPU_BUSY`；
3. **所有带路径的请求接口必须过 `path_guard`**，只接受程序根、数据根与显式白名单内的路径。

规模：后端 134 个 Python 模块约 3.0 万行 / **82 条路由**（`/api` 与 `/v1` 双挂载同一套 handler）；
前端 51 个 `.vue`/`.ts` 源文件约 8.6 千行。

### 目录结构

```text
backend/
  app.py            组合根：中间件、lifespan、异常处理、双前缀挂载、SPA 回退
  api/              HTTP 层：deps.py（共享单例 + 响应整形）+ routers/（8 个模块）
  domain/           纯逻辑层：行解析、语言分段、发音文本、发音词典、时长估算
  infra/            基础设施：atomic / jsonstore / logging / ids / paths / proc / gpu / nltk_data
  engine/           GPT-SoVITS 推理适配（含预热与就绪判定）
  pipeline/         合成流水线（逐行、take 选择、hooks 注入，不 import core）
  services/         业务服务：core、媒体入库、声线卡、任务注册表、训练、溯源、配额、保留策略
  tests/            59 个测试文件
frontend/
  src/              主应用（工作台 / 声音库 / 记录 + 弹窗）
  src/bootstrap/    首启引导页（独立 Vite 入口，主 chunk 零引用，CI 有隔离守卫）
  bootstrap.html    引导页 HTML 入口
desktop/
  shell/            瘦壳：单实例互斥 + bootstrap 迷你后端 + 无边框换窗（shell.py / bootstrap_*.py）
  packaging/        安装包流水线：launcher.cs / build.ps1 / build_installer.ps1 / installer.iss / sign.ps1
  preview/          pywebview 预览壳（不参与安装包）
tools/              本地合成、WebUI 启动、训练封装
scripts/            训练链、数据集准备、回归台架、验收脚本
assets/             口音包/风格包清单、Logo、内置 NLTK 资源
docs/               架构、桌面封装、审查记录、使用手册
examples/           示例台词
patches/            发音补丁
GPT-SoVITS/         GPT-SoVITS v2Pro 引擎与模型（gitignored）
```

### 本地 API

- 内部前缀 `/api/*` 供 WebUI 使用，随界面演进、不承诺稳定；
- 对外契约 `/v1/*`，与 `/api` 是同一套 handler 双挂载，只增不改；契约见 [docs/API_V1.md](docs/API_V1.md)；
- 交互式文档 `GET /docs`，机器可读 `GET /openapi.json`；
- 错误响应统一 `{"detail": "中文说明", "code": "NOT_FOUND"}`。

```powershell
curl.exe http://127.0.0.1:7860/v1/health
curl.exe http://127.0.0.1:7860/v1/jobs
```

### 环境变量

**数据与启动**

| 变量 | 作用 | 默认 |
|---|---|---|
| `XIANGHUA_HOME` | 数据根（`.guangpu_webui` / `output` / 引擎扫描都在它下面） | 未设置 = 仓库根 |
| `XIANGHUA_SERVER_NAME` / `XIANGHUA_SERVER_PORT` | 监听地址与端口 | `127.0.0.1` / `7860` |
| `XIANGHUA_FRONTEND_DIST` | 前端产物目录 | `frontend/dist` |
| `XIANGHUA_LOG_LEVEL` / `XIANGHUA_LOG_JSON` | 日志级别 / JSON 行输出 | `INFO` / 关 |

**安全与访问控制**（服务默认只绑回环）

| 变量 | 作用 |
|---|---|
| `XIANGHUA_API_TOKEN` | 桌面版每次启动注入的一次性 token；设置后浏览器会话与写请求需带它 |
| `XIANGHUA_API_KEY` | 设置后 `/v1` 需 Bearer / `X-API-Key`（`/api` 本机 WebUI 免鉴权） |
| `XIANGHUA_API_KEYS_FILE` | 多租户模式：密钥注册表 JSON，经 `/api/api-keys` 管理配额 |
| `XIANGHUA_ALLOWED_HOSTS` | 允许的 `Host` 白名单（默认 `localhost,127.0.0.1,[::1],testserver`） |
| `XIANGHUA_ALLOW_REMOTE_HOSTS` | 局域网部署时关闭 Host 校验（**`/api` 无鉴权，必须放在反向代理之后**） |
| `XIANGHUA_ALLOWED_PATH_ROOTS` | 为路径接口追加白名单根目录 |
| `XIANGHUA_ALLOW_PRONUNCIATION_PATCH` | 开启发音补丁导入（默认关，补丁只能改 `GPT_SoVITS/text/`） |
| `XIANGHUA_MAX_MEDIA_BYTES` | 单个媒体上传上限（默认 2 GiB） |
| `XIANGHUA_SYNTHESIS_QUEUE_MAX` / `XIANGHUA_SYNTHESIS_MAX_BODY_BYTES` | 合成并发上限 / 请求体上限 |

**运行行为**

| 变量 | 作用 | 默认 |
|---|---|---|
| `XIANGHUA_PROVENANCE` | 设为 `0` 关闭每条输出的签名溯源 sidecar | 开 |
| `XIANGHUA_ALLOW_MODEL_DOWNLOAD` | 设为 `1` 才允许缺失模型时联网自动下载（默认拒绝，防请求内静默拉 GB 级模型） | 关 |
| `XIANGHUA_DL_CONNECTIONS` | 首启引导的多线程下载连接数 | `6` |
| `XIANGHUA_ENGINE_REPO` | 引擎托管仓（安装形态首启下载源） | `Piyuanc/XiangHua-Engine` |
| `XIANGHUA_WHISPER_IDLE_UNLOAD` | Whisper 空闲卸载秒数，`0` 关闭 | `300` |
| `TAKE_SELECTION` | 设为 `0` 关闭「读回自选 take」（默认对灾难输出自动重试最多 3 次） | 开 |
| `XIANGHUA_GPU_TESTS` | 设为 `1` 才跑真实推理冒烟测试 | 关 |

### 引擎与验收口径

默认是「清晰优先」预设（GPT-SoVITS v2Pro 底模 + 干净参考音 + `accent_level=off`），**它不代表最终音色模型**：
参考音随你上传的素材变化，以当前配置为准，不要照抄别人的路径。

可懂度与相似度必须一起看，缺一不可：

```powershell
# 20 句固定回归（清晰 / 技术 / 轻中浓广普四组）+ 同文本口音交换
.\.venv\Scripts\python.exe scripts\tts_regression.py
# 复用已生成音频只重算指标
.\.venv\Scripts\python.exe scripts\tts_regression.py --skip-synthesis
```

报告写到 `output/tts_regression/report.json`；CER 是可懂度护栏，SECS 是音色相似度。
确定性边界：**每次全新进程**跑同一 seed 字节一致；同进程内重复调用不一致，属引擎预期行为（`scripts/seed_determinism_check.py` 可复核）。

---

## 文档索引

| 文档 | 什么时候看 |
|---|---|
| [使用手册（图文）](docs/USER_MANUAL.md) | 想按步骤把软件用起来 |
| [WebUI 界面说明](docs/WEBUI_GUIDE.md) | 想知道每个界面元素的含义 |
| [训练指南](docs/TRAINING_GUIDE.md) | 想自己训练声线 |
| [架构：音色/发音/韵律/口音四分离](docs/ARCHITECTURE.md) | 想理解为什么这样设计 |
| [桌面封装评估](docs/DESKTOP_PACKAGING_EVALUATION.md) | 想打包 / 分发 / 评估许可 |
| [瘦壳重构方案](docs/DESKTOP_SHELL_THIN_PLAN.md) | 想改桌面壳与首启引导 |
| [壳 UX 冒烟记录](docs/DESKTOP_SHELL_UX_FINDINGS.md) | 想查某个壳层 bug 的来龙去脉 |
| [2026-12 深度审查 R1](docs/REVIEW_2026-12.md) | 想看缺陷清单与修复契约 |
| [审查与重构记录（2026-11）](docs/REFACTOR_2026-11.md) | 想看分层与工程化是怎么来的 |
| [项目持久记忆](docs/PROJECT_MEMORY.md) | 接手这个仓库，按时间线读 |
| [/v1 API 契约](docs/API_V1.md) | 要做集成 |
| [B2B 角色声线 API 与授权策略](docs/B2B_VOICE_API_STRATEGY.md) | 想看商业路线 |

---

## 声音使用边界

- **只使用自己的声音，或已取得明确授权的配音演员 / 版权方声音。**
- 不做无授权声线爬取，不克隆动漫角色、公众人物或第三方配音演员。
- 商用输出必须有 `license_id`、授权范围和可验证记录（溯源 sidecar 已为此准备）。
- 声纹属于敏感个人信息；训练和商用前必须取得单独同意。

---

## License

本项目自有代码采用 **GNU Affero General Public License v3.0（AGPL-3.0）**，全文见 [LICENSE](LICENSE)。
可以自由使用、修改、分发（含商用）；把修改版作为网络服务对外提供时，须同样以 AGPL-3.0 开放对应源代码；
需要闭源集成或商业托管豁免可另行协商。

第三方组件许可各自保留：GPT-SoVITS 为 MIT，其余按其仓库声明执行，不因本项目采用 AGPL 而改变。
模型许可与分发风险逐项核实见 [桌面封装评估 §8](docs/DESKTOP_PACKAGING_EVALUATION.md)。

© 2026 MouYuc
