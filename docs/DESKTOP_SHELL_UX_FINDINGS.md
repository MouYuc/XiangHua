# 桌面壳 UX 冒烟问题记录（computer use）

更新时间：2026-11-30
方式：CDP 驱动 WebView2 模拟人类使用（`desktop/shell/ux_drive*.py`）——
真实鼠标事件点击、真实截图（`desktop/shell/shots/`）、控制台异常与失败请求全程收集。
两轮：dev 形态全流程 + **安装形态完整 e2e**（静默安装到 G 盘项目目录 → 首启引导
真下载依赖 → 引擎预热 → 真实合成出音频产物）。
关联：`docs/DESKTOP_SHELL_THIN_PLAN.md` §4（R4 干净虚拟机验收仍待，本记录不替代）。

---

## 0. 结论

**引导→进入→浏览→退出的主链全通**（换窗瞬时、应用窗内工作台/声音库/记录渲染正常、
优雅退出后零残留进程）。模拟人类使用抓出 **2 条壳层真 bug（B1/B2）+ 6 条打包链路
blocker/major（B3–B8）+ 2 条 UX 项（U1/U2）**，均已修复并复测。

## 1. 已修复（本轮，修复后端到端复测通过）

| # | 级别 | 问题 | 根因 | 修复与防复发 |
|---|---|---|---|---|
| B1 | major | **单实例互斥失效**：启动数秒后 7869 互斥端口即关闭，双开保护形同虚设（双后端会双占 GPU） | `main()` 里 `if acquire_single_instance() is None:` 未保留返回值——socket 被 GC 回收即释放端口（旧 launcher 以 `mutex =` 存引用，瘦壳重写时丢了） | `mutex = acquire_single_instance()`；`test_shell_api.py::test_single_instance_socket_keeps_reference` 源码扫描钉死裸调用形态 |
| B2 | major | **换窗后桥关窗失效**：进入应用后程序化 `win_close` 对已销毁的旧引导窗 no-op，壳进程与后端全部滞留 | `ShellApi._win` 只在 `main()` 里赋值一次，`enter_app` 换窗后不跟随 | `enter_app` 内 `self._win = new_win`；`test_enter_app_tracks_new_window`（FakeWindow 注入）钉死「换窗后 win_close 必须关掉活窗」 |

复测证据：重启壳 → 引导 → 进入像话 → 桥调 `win_close` → shell.log
`壳退出：bootstrap 服务与后端清理完成` → python/uvicorn 进程零残留、7860 释放。

## 2. 已修（2026-11-30 审计轮，原「待修」两项已落地）

| # | 级别 | 问题 | 现场 | 修复 |
|---|---|---|---|---|
| U1 | minor（体验） | **记录页 404 风暴**：历史条目引用的音频文件已清理，页面仍逐条请求 `/api/files/<hash>`，一次导航 30+ 条 404 与控制台错误 | 冒烟 12:37:45 连续 `http-fail 404 /api/files/*` | 后端 `GET /api/history` 读出时附加只读 `exists`（不落盘，`history_store._with_file_exists` + `resolve_download` 同源判定）；前端 `playable()` 据 `exists===false` 跳过播放器并显示「音频已清理」，缺失判定不依赖旧后端字段（向后兼容）。时长列「—」属 history 只记成功条目的旧缺口，未动。 |
| U2 | minor（噪音） | **引导页 favicon 404**：dist 无 favicon.ico，控制台一条错误日志 | 冒烟 12:37:11 `log-error 404` | `frontend/bootstrap.html` 加 `<link rel="icon" href="./logo.png">`（dist 已带 logo.png）；顺带补 `<meta name="viewport">`。 |

同一轮审计还修了引导页两个真实缺陷（不在原记录里）：

| # | 级别 | 问题 | 修复 |
|---|---|---|---|
| U3 | major | 引导页缺全局 reset（只引 `tokens.css`）：body 8px UA margin 露白边、html/body 无高度使 `.body-wrap{height:100%}` 失效 → 下半屏纯白、内部滚动失效 | 新增 `frontend/src/bootstrap/entry.css`（margin/height/box-sizing/纸面色 + `body{overflow:hidden}`），`main.ts` 在 tokens.css 之后引入；headless Edge 截图复测：整幅均为纸面色，白边与白底消失 |
| U4 | major | 资产下载失败后「下载」按钮死点击：失败态 `stage` 也是 `done`，`dl_start` 按 `stage in (running, done)` 直接 return，接口仍回 `ok:true` | 守卫改为「运行中 或 已成功」才幂等返回，失败态允许重跑（`.part` 续传不丢进度）；`test_bootstrap_assets.py::test_dl_start_retries_after_failure_but_not_after_success` 钉死 |

## 3. 观察与正向确认

- 引导页秒开：壳启动到桥可用 **579 ms**（含 GUI 初始化）；导航时长 47 ms；
  体检行/资产行在两三拍轮询内渲染完整（截图 01-03）。
- 换窗（进入像话）瞬时完成：shell.log 12:40:15 换窗 → 应用窗完整渲染真实数据
  （工作台/检查器/参数区，截图 04-07）。
- 桥枚举面实测干净：get_functions 只见 6 个公开方法，0m 的枚举灾难无复发。
- 已知边界：全新机器的 10GB 首启下载与下载按钮交互**未在本冒烟覆盖**（10GB 级成本，
  且 dev 的 bin 落点在仓库外）——仍以 R4 干净虚拟机验收为准。
- 驱动侧备忘：换窗后新页面 CDP 握手有数秒 500 窗口期（renderer 未就绪），
  驱动需重试——调试基建问题，非产品缺陷。

---

# 安装形态完整 e2e（第二轮，2026-11-30 下午）

场景：1.0.x 安装包静默装到 `G:\Clone-youself\desktop\e2e\app`（用户指示不装 C 盘），
数据根 `e2e\data`，引擎/模型以 junction 复用仓库资产；首启引导真下载依赖（uv 缓存加速）、
引擎预热、真实合成。**最终结果：全链跑通，产出真实音频产物
`desktop/shell/shots/e2e_synthesis_artifact.mp3`（68,300 字节，安装版 GPU 真实合成）。**

## 修复的 bug（B3-B6，均已修并复测）

| # | 级别 | 问题 | 根因 | 修复 |
|---|---|---|---|---|
| B3 | blocker | 首启依赖安装把包体搞坏：`pydantic_core` 的 .pyd 被锁（os error 5）→ uv 事务半途而废 → fastapi 整体损坏、后端永远起不来 | 壳进程与后端共用 site-packages：壳启动即加载 `_pydantic_core.pyd`（Windows 锁死已加载 DLL），requirements 安装任何版本变动都写不进去。第一版修复只钉 fastapi/uvicorn 版本仍漏 pydantic（传递依赖）——**版本对齐方案不可靠** | **隔离**：壳的 fastapi/uvicorn 装独立 `shell_libs\`（uv --target + ISS 映射 + shell.py sys.path 注入），与 site-packages 永不接触 |
| B4 | major | 后端子进程死后引导页**永久死路**（status 只在 port 未定时拉起，proc 死了不重置）；且首版重试修复无上限造成 12 次拉起风暴 | — | `_reset_if_dead` 重试 + **5 次上限**；`deps.ok=False` 闸门（fresh 验证失败绝不拉起） |
| B5 | blocker | 预热失败 `No module named 'ffmpeg'` | 引擎 `TTS.py` 硬 import ffmpeg；`ffmpeg-python` 在 .venv 有、requirements.txt 从未钉——**只在打包形态暴露** | requirements.txt 补钉 |
| B6 | blocker | 预热连续失败：pytorch_lightning → matplotlib → peft → pandas… | **引擎直接依赖从未进任何清单**（.venv 历史手工攒出）；且 eunjeon/pyopenjtalk/jieba-fast 无 cp310-win wheel，embeddable Python 无头文件装不了 | requirements 补钉 27 个直依赖；三个源码编译包以 .venv 同版本拷贝兜底（setuptools 需 <81，pkg_resources 已被新 setuptools 移除——另一颗雷） |
| B7 | major | deps 探测假阳性：壳进程内 `__import__` 探测被 sys.modules 缓存骗过，包体已坏仍报"就绪" | fastapi 在壳进程启动时已 import | `deps_fresh_check`：收尾验证走**全新子进程** import（所见即用户所得），失败自动 `--reinstall` 修复一轮 |

## 新观察（未修，记录在案）

| # | 级别 | 观察 |
|---|---|---|
| O1 | minor | 行级失败静默：合成任务可 done 0/1（音频缺失），错误只在 `/api/synthesis/status/{id}` 明细里——UI 轮询 `/api/jobs` 的主路径上看不到，用户会以为成功 |
| O2 | minor | 默认配置回落参考音指向引擎仓不存在的切片名（`训练.wav_0000191040…`），首次合成必然 ValueError；建议 default_config 校验文件存在性后再落 |
| O3 | 确认项 | `POST /api/reference-audio` 只建档不改 config——向导/设置页 UI 是显式 PUT 的；API 直用者会踩（文档化即可） |
| O4 | 调试基建 | WebView2 多次换窗后，远程调试面对新 renderer 可能持续挂起（Runtime.enable 超时）——影响自动化测试连续性，不影响用户 |
| O5 | 依赖治理 | requirements "直依赖钉扎"设计 + .venv 手工漂移 = 打包形态必然缺包。B6 补丁后已收敛，但**下一次引擎升级必须重跑本 e2e**（engine_dep_scan.py 可复用） |

## B8：卸载残留 4.4GB（2026-11-30 16:10，用户提问揭出，✅ 已修）

用户验收提问「我们没做 uninstall 嘛？」——此前确实只对 1.0.0 做过一次中断态卸载
（当时把 4.4GB 残留误判为"预期保留"），1.0.4 终验后是暴力删目录，没走卸载流程。
补做的正式卸载验收（1.0.4 + 首启残留状态）：

- ✅ 快捷方式（桌面/开始菜单）移除、HKCU 卸载注册表项移除（0 残留）
- ✅ 数据根完好（引擎/模型 junction 不被触碰）
- ❌→✅ 程序目录残留 4.4GB：首启 uv 装的 torch 等包不在 Inno 安装日志里；
  完整首启后残留将达 6.6GB+
- **修复**：`installer.iss` `[UninstallDelete] Type: filesandordirs; Name: "{app}"`
  （用户资产全在数据根，程序目录可整体清；便携 zip 不走卸载器；用户手工把 home=
  指进安装目录则自担）
- **复测**：1.0.5 装即卸 → 程序目录零残留、数据根完好。终版安装包 = **1.0.5**。

## B11：退出不干净 + 进入慢（2026-11-30 深夜，用户反馈，✅ 已修）

- **退出不干净**：壳「复用活后端」（owned=False）时关窗只杀自己生的进程——复用的
  旧后端带着 10GB 提交内存永远存活。修复：shutdown() 对复用后端按端口追杀
  （psutil net_connections 找监听者，只杀 python，跳过自己）；已实测。
- **进入慢**：用户点进入时恰逢后端被重启中，enter 等 respawn（90 秒上限）——
  瞬时状态非缺陷；真实值复测：重启+治理后提交 **6.2GB**（此前 10.2GB）、
  引擎 ready、读回/whisper 未驻留（懒加载+治理①生效）、enter_ready=True。

## 产物清单（终版）

- 安装包：`desktop/packaging/build/installer/XiangHua-1.0.5-setup.exe`（87.1MB，含 B1-B8
  全部修复 + wheelhouse 随包 + **卸载零残留**）；1.0.2/1.0.3/1.0.4 为中间迭代版。
  **体积口径说明**：87.1MB 是「wheelhouse 随包 + 壳依赖隔离」之后的值；
  `DESKTOP_PACKAGING_EVALUATION.md` 写的 22.6MB 是 2026-11-23 的不含 wheelhouse 瘦身集，
  两者是不同阶段口径，不是矛盾。
- 真实音频：`desktop/shell/shots/e2e_104_synthesis_artifact.mp3`（**1.0.4 全自动首启后
  真实合成**，78,668 字节；素材为引擎仓内已授权参考音，产物仅本地诊断不外发——0f 合规边界同款）
- 截图 10+ 张（引导页/体检/资产/应用窗，`desktop/shell/shots/`）
- 现场数据：`ux_findings.jsonl`、`shell.log`/`backend.log`（位于 `desktop/shell/`，e2e 实例已全清）
- 可复用工具：`engine_dep_scan.py`（引擎依赖差集扫描）、`e2e_full_chain.py`（上传→配置→预热→合成→产物）、
  `build_wheelhouse.py`（从 .venv 合成 wheel）、`ux_drive*.py`（CDP 驱动）

## 1.0.4 终验记录（2026-11-30 15:49-15:56，本机干净目录）

静默装 G 盘 → 首启引导：依赖安装（含 **wheelhouse 自动安装**）→ fresh 验证
done/True → 后端自动拉起 → **引擎预热 ready（零人工干预）** → CDP 真实点击
「进入像话」→ 换窗 → 参考音上传（自动 ASR）→ PUT config → 合成 **1/1** →
产物 78,668 字节落盘 → e2e 实例全清。B6 闭环。
（应用窗截图因 O4 CDP 调试面问题跳过；音频产物即成功证据。）

## 1.0.7：本机使用形态验收 + 两处交互改版（2026-11-30 晚，用户真实使用驱动）

**use 实例**（desktop/xianghua.conf：python=仓库 .venv、workdir/home=仓库布局）——
用户直接在自己的完整环境里使用像话（声线卡/历史/引擎全就位）。

| # | 问题（用户反馈） | 修复 |
|---|---|---|
| B9 | 「待安装」永远不可点：环境已齐的机器上 deps 探测返回空缺失，状态机停在 idle/None → 运行环境行卡待安装无按钮、进入按钮永远灰 | 状态机补迁移：探测空缺失且未定 → 直接记 done/True（跳过安装）；UI 运行环境行补显式「安装」按钮兜底 |
| B10 | 点「进入像话」弹新窗，不沿用原桌面窗口（用户反馈） | 改为**同窗导航**（window.load_url，spike S1 桥重注入背书）+ 主应用在壳内运行时自渲染桌面标题栏（DesktopTitlebar.vue：拖拽/最小化/关闭/边缘缩放，浏览器直开不渲染） |

**终验（CDP 实测）**：同窗导航通过（页面数 1、无新窗）、桥重注入 True、
桌面标题栏渲染 True、应用窗完整可用——截图 `70_use_same_window_app.png`
（工作台 + 桌面标题栏 + 两条已完成合成）。终版安装包 **1.0.7**。

## R4-lite 空白机模拟 + 引导页融合版改版（2026-11-30 晚）

**R4-lite（r4_sim.ps1）**：本机模拟空白用户机——隔离 uv 缓存（真下载）、最小 PATH
（无 ffmpeg/uv/python）、空数据根、自包含安装目录。真实下载完成：torch 5GB +
requirements + wheelhouse + 引擎 7.6GB（ModelScope）+ Whisper 2.9GB + SenseVoice
0.9GB。断点续传验证过（实例中断后重进即续）。

**融合版引导页（用户从 W1/W2/W3、X1/X2 五稿中拍板「波形+极简列表」融合）**：
- 后端：status 新增 `agg` 聚合（总进度/速度/ETA/最小进入条件/归一条目，
  deps 折叠为"运行环境"项并按 6GB 权重计）；`ENTER_REQUIRED = 引擎 + 读回`，
  whisper/ffmpeg 标可选（进入后可补）
- 前端：波形进度为英雄（64 根确定性柱，墨色灌满/琥珀当前/失败红）+ ETA 大标题
  + 五行极简列表 + 技术详情折叠；whisper/ffmpeg 可选语义上版面
- 验证：桌面 39 + 前端 73 + tsc 0 + build 全绿；热替换进 r4sim 实例后
  **用户真人点击「进入像话」进入应用窗**，关窗时优雅退出链路完整执行
  （22:23:48 enter_app → 22:23:51 壳退出：清理完成）
- r4sim 环境已就绪（全部资产已下载）：随时可重新启动直接进入使用
