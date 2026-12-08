# 桌面壳瘦身重构方案（pywebview 留任 · 交互迁移 Web 层）

更新时间：2026-11-30
状态：**步骤 1–7 全部实施完成**——瘦壳 `desktop/shell/shell.py` + bootstrap 迷你后端 +
Vue 引导页已在 dev 与安装形态跑通；打包入口（`xianghua.conf` 的 `script=`）已切到
`app\shell.py`，旧内嵌向导壳已退役、源文件不入库（仅本机保留一个版本周期）。
背景讨论：2026-11-29 会话。用户核心反馈：① 壳层「反反复复调整」疲劳；② 首启交互不及预期。
结论方向：**不迁 Electron（押后），把交互从壳进程搬回 Web 层，壳削到只剩三件事。**
前提阅读：`docs/DESKTOP_PACKAGING_EVALUATION.md`、`docs/PROJECT_MEMORY.md` §0o。

---

## 0. 一句话结论

把 `app_launcher_v2.py`（1087 行：壳 + 向导 + 下载器 + 依赖引导）拆成
**「~150 行瘦壳 + bootstrap 迷你后端 + Vue 引导页」** 三件套——
向导从此在 Vite 热更新回路里迭代（与合成页同一工程、同一套设计语言），
壳写完几乎不再改动；Electron 迁移押后到「需要更新器/托盘门面」时再做。

---

## 1. 病灶（为什么反反复复、为什么交互不及预期）

| 现状 | 后果 |
|---|---|
| 向导是 `app_launcher_v2.py` 内嵌 HTML/JS 字符串（742-998 行） | 改一个按钮 = 重启壳进程重走桥接；无 HMR、无 DevTools、无组件库 |
| 向导游离于前端工程之外 | 没有 tokens.css 设计体系、没有 Vue 组件、没有测试；「下载按钮从未接线」「标题栏穿透」这类事只能靠手伺候 |
| 「资产是否就绪」判定在壳与 backend 各一份 | 注释里写「逐字段对齐」——对齐靠人肉维护，双真相源 |
| 交互逻辑长在 pywebview 桥接面上 | 桥接层的每个怪病（0m 的建桥卡死、窗口时序）都直接砸在用户体验最敏感的首启路径上 |

关键认知：**pywebview 渲染本身不是问题，交互长在迭代最慢的地方才是。**
DSH/ComfyUI Desktop 的共同点正是壳几乎不含交互逻辑，交互全在 Web 层。

## 2. 目标架构

```
XiangHua.exe (launcher.cs，不变)
  └─ pythonw shell.py（~150 行瘦壳：单实例 → 探测 → 开窗 → 管进程生命周期）
       ├─ 依赖缺失时：启动 bootstrap_app.py（迷你 FastAPI，随包）
       │     └─ 窗口指向 http://127.0.0.1:<port>/bootstrap.html（Vue 引导页）
       ├─ 依赖装完：bootstrap 拉起真正 uvicorn backend.app
       └─ 窗口导航到 http://127.0.0.1:<port>/（正式 WebUI，同一窗口）
```

三个新件（全部新增，现网行为不动）：

| 件 | 路径 | 职责 | 规模预估 |
|---|---|---|---|
| 瘦壳 | `desktop/shell/shell.py` | 单实例互斥、依赖探测（复用现 deps_missing 逻辑）、create_window、子进程生命周期、窗口控制桥（win_min/win_close） | ~150 行 |
| bootstrap 后端 | `desktop/shell/bootstrap_app.py` + `bootstrap_assets.py` | 引导期唯一 HTTP 面：依赖安装、资产下载、状态查询；`bootstrap_assets.py` 由现 launcher 的下载器整体平移（断点续传/镜像轮换/引擎 ModelScope 逻辑不重写） | ~350 行（大部分平移） |
| Vue 引导页 | `frontend/bootstrap.html` + `frontend/src/bootstrap/`（独立 Vite 入口，复用 tokens.css/base.css） | 进度、失败重试、可行动文案、进入按钮 | ~300 行 |

**壳依赖增量**：随包 runtime 增加 `fastapi + uvicorn`（解压后约 20-30MB），
换取「首启从第 0 秒起就有 HTTP 面」——引导页与正式页同构，file:// 模式退役。

### 2.1 bootstrap API 契约（草案）

```
GET  /api/bootstrap/status
     → { deps: {missing: [], stage, lines, error},
         assets: [{key, label, present, stage, ok, got, total, note, error}],
         backend: {ready, port} }
POST /api/bootstrap/deps/install          # uv pip install torch→requirements（现逻辑平移）
POST /api/bootstrap/assets/{key}/download # ffmpeg|whisper|sensevoice|engine
POST /api/bootstrap/enter                 # 拉起真后端 → { url: "http://127.0.0.1:7860/" }
```

前端轮询 `status`（500ms–1s，沿用 `usePolling` 语义）；引导页不再是数据孤岛，
「是否就绪」真相源收敛到 bootstrap 后端一份（与 backend 的解析同构判定保留一份实现）。

### 2.2 与现状的行为差异

| 现状 | 目标 |
|---|---|
| 向导窗 file://（GUI 线程 HTTP 被饿死的规避） | bootstrap 后端是真 HTTP（fastapi 在壳进程内常驻线程），无饿死问题；file:// 退役 |
| 「进入像话」= 先建新窗后销毁旧窗（0m 修复的时序戏法） | 同一窗口导航（`window.load_url`），零窗口间隙不存在 |
| 检查项/下载状态由壳 JS 渲染 | Vue 组件 + tokens.css 纸面设计 + 设计体系内的加载/失败态 |

## 3. 风险清单（含已识别的 spike 项）

| # | 风险 | 等级 | 对策 |
|---|---|---|---|
| S1 | pywebview 跨源导航后 js_api 是否重新注入 | ✅ **已验证通过（2026-11-29 spike，见 §3.1）** | 无需 fallback：一个窗口 + 导航方案成立 |
| S2 | 壳进程内跑 uv pip install 时 GUI 线程饿死（0m 教训：import 期重活不能挡 GUI） | 中→**低（饿死论已被 spike 证伪）** | 保留纪律：一切重活进 `webview.start` 回调后的后台线程；bootstrap 下载/安装线程不 import torch（2026-11-30 审计：deps 探测改 `find_spec`，此前 `__import__` 会把 torch 拉进壳进程）。0m 的「HTTP 饿死」实为当年 js_api 枚举 bug 的伴生症状（见 §3.1） |
| S3 | 嵌入式 Python 缺 fastapi 时 bootstrap 自身不可用 | 低 | fastapi/uvicorn 进壳依赖清单（build_installer.ps1 同步），装机冒烟加一条 import 断言 |
| S4 | 引导页打包时机：frontend dist 随包但真后端未就绪时由谁服务 | 低 | bootstrap 后端直接服务 `frontend/dist`（`XIANGHUA_FRONTEND_DIST` 同源逻辑复用）；bootstrap.html 是独立 Vite 入口，不进主应用 chunk |
| S5 | 双入口后主前端误引 bootstrap 代码（或反向） | 低 | `src/bootstrap/` 独立目录 + 独立入口 ts；CI 加一条 grep 守卫 |

## 3.1 Spike S1 结论记录（2026-11-29，`desktop/shell/spike_s1.py`，pywebview 6.2.1 + WebView2）

环境：`.venv` + `desktop/preview/_vendor`（proxy_tools 桩）；两个 uvicorn/fastapi 应用
分驻 127.0.0.1:7871/7872，页面结果双通道回传（HTTP POST /beacon + 桥 api.log）。

| # | 验证项 | 结果 | 关键证据 |
|---|---|---|---|
| 1 | 初始 HTTP 页桥注入 | ✅ | 首探针 `bridge:false` → 同秒 `pywebviewready` 触发后 `bridge:true`，api.log 调用成功 |
| 2 | **跨源导航**（location.href 7871→7872） | ✅ | 新页面**再次收到 `pywebviewready`**，probe 0ms 即 `bridge:true`；`@bridge` 记录到达 |
| 3 | Python `window.load_url` 导航 | ✅ | 回跳页同样立即重注入（probe 0ms `bridge:true`） |
| 4 | 壳进程内 HTTP（uvicorn daemon 线程）| ✅ 不饿死 | GUI 循环运行期间外部进程 8 轮×2 端口全 200；页面 GET（渲染）与 POST（beacon）全通 |

**实现规范（写代码时必须遵守）**：

- 每个文档独立注入桥；早期探针可能 false（~0.4s 内），**一切桥交互必须等
  `pywebviewready` 事件**（现向导页 boot() 的轮询模式即正确姿势，保留）。
- 页面侧 `fetch().catch()` 会吞 HTTP 错误码——bootstrap 页所有请求失败必须
  显式 `r.ok` 检查并把错误送进 UI，不能只 catch。
- **工具坑**：`from __future__ import annotations` + 函数内 `from fastapi import
  Request` → 注解字符串按模块全局解析失败 → FastAPI 把 `request` 参数降级成
  query 参数，所有 POST 422（`loc:["query","request"]`，本次 spike 实测）。
  `bootstrap_app.py` 必须**模块顶层导入 fastapi 全件**。
- spike 产物保留在 `desktop/shell/`（`spike_s1.py` + `spike_s1_result.jsonl` +
  三个辅助探针脚本），可作为瘦壳实现时的回归参照；辅助脚本清理待用户确认。

## 4. 迁移步骤（批准后执行，每步可独立验证）

1. **Spike S1 ✅ 已完成（2026-11-29）**：跨源导航 + 桥注入验证通过，结论见 §3.1。
2. **平移下载器 ✅ 已完成（2026-11-30）**：`bootstrap_config.py`（conf 解析 + ShellConfig）与
   `bootstrap_assets.py`（下载器全量：断点续传/镜像轮换/ModelScope 引擎/占位 blob 容错/skip 清单）
   落位 `desktop/shell/`；`app_launcher_v2.py` 改为委托（1087 → 784 行，该文件已于
   步骤 7 退役），行为保持经
   新旧部署副本逐项比对（SMOKE OK）+ 12 项回归测试
   （`desktop/shell/tests/`，不进后端 pytest 基线）。**注意**：`build/portable`、
   `build/installer/stage` 里的旧副本仍为平移前版本，下次构建时由 build 脚本同步；
   stage 清单需加入 `desktop/shell/` 两模块（步骤 5）。
3. **bootstrap_app.py ✅ 已完成（2026-11-30，子 agent bootstrap-app）**：契约四端点 +
   静态服务（dist 缺失时内嵌兜底页，绝不 500）+ `BootstrapRuntime` 实例化状态机
   （deps/后端管理，按 `BootstrapRuntime` 实例隔离；下载状态 `_DL_STATE` 为模块级
   共享，生产单实例无影响）；install 的"检测中拒绝盲装"
   返回 `{"ok": false, "error"}`；`app.state.shutdown` 幂等清理入口（集成者补齐）。
4. **Vue 引导页 ✅ 已完成（2026-11-30，子 agent bootstrap-ui）**：`frontend/bootstrap.html`
   独立入口 + `src/bootstrap/`（api/bridge/edgeResize/types 组件化），仅引 tokens.css
   （+ 本入口最小基线 `entry.css`，2026-11-30 审计补：缺它时 body 8px 白边、下半屏白底）；
   主 chunk 零 bootstrap 引用（bootstrap JS 9.10KB / CSS 3.72KB）；前端 **73 passed**
   （既有 58 零漂移 + 新增 15）、vue-tsc 0 错误、build 通过。api 层对 200+`{"ok":false}`
   的显式拒绝做了抛错处理（集成补丁，73 仍全绿）。
5. **瘦壳 + 打包脚本 ✅ 已完成（2026-11-30，子 agent thin-shell）**：`desktop/shell/shell.py`
   214 行（单实例→bootstrap 服务→无边框引导窗→ShellApi 六方法桥面→enter_app
   先建后销换窗）；build_installer.ps1 / build.ps1 stage 四模块 + 壳依赖加 fastapi/uvicorn。
   **对 §2.2 的一处修正**：「进入像话」不是同窗导航而是**换窗**（引导窗 frameless 无法
   中途摘属性，正式应用需要系统标题栏）——沿用 0m 实证的先建后销顺序，spike 的
   桥重注入结论保证新窗桥可用。
6. **真机冒烟 ✅ 已完成（2026-11-30）**：dev 形态全链（引导→依赖→自动拉起后端→进入）
   与安装形态完整 e2e（静默安装→首启真下载依赖→引擎预热→真实合成出音频）均跑通，
   记录见 `docs/DESKTOP_SHELL_UX_FINDINGS.md`；全新机器 10GB 首启下载仍以 R4 干净
   虚拟机验收为准。
7. **旧壳退役 ✅ 已完成（2026-11-30）**：`app_launcher_v2.py` 已退役（源文件不入库）
   （保留一个版本周期，删除需另行确认），打包与 dev 的 `script=` 均改指 `shell.py`，
   `launcher.cs` 缺省 script 同步改 `app\shell.py`；迁移期等价性冒烟
   `smoke_step2.py` 随之移除。

**入口现状（2026-11-30 起）**：`build.ps1 -Mode dev` → `desktop\shell\shell.py`；
portable / 安装包 → `app\shell.py`；`desktop/preview/launcher.py` 仅保留为评估期
独立预览工具（不在任何构建路径上）。

**集成冒烟（2026-11-30，dev 形态全链通过）**：临时 conf（workdir=仓库根，已删）→
`python desktop/shell/shell.py` → bootstrap 服务 63629 → 引导页（dist 构建）加载并轮询 →
deps 探测（当时为进程内 `__import__`，2026-11-30 审计已改为 `find_spec`，壳进程不再 import torch）→ **UI 轮询触发后端自动拉起 7860** → POST /enter 返回
`http://127.0.0.1:7860/` → 真后端 `/api/overview` 200 → 收壳，无残留进程。
引导页加载、依赖判定、后端拉起、进入应用四段全通；全新机器的 10GB 首启下载
（R4 场景）留待干净虚拟机验收。

**Computer-use 冒烟（2026-11-30，CDP 模拟人类使用）**：真实点击/截图/控制台收集，
主链全通；抓出并修复 2 条真 bug（单实例互斥 socket 被 GC、换窗后 `_win` 不跟随），
另记录 2 条 UX 待修（记录页 404 风暴、引导页 favicon 404）——
详见 `docs/DESKTOP_SHELL_UX_FINDINGS.md`。

**不做（本轮明确排除）**：自动更新器、托盘、Electron、下载源变更、下载器重写、backend 与主前端任何行为改动。

## 5. Electron 为什么押后（以及为什么不冲突）

- 用户痛点（反复调整 + 首启交互）的根因是**交互所在层的迭代回路**，本方案直接解决；
  Electron 解决的是另一件事——壳层门面生态（更新器/托盘/崩溃报告）。
- Electron 的真实增量依赖更新 feed 基础设施（DSH 有 download.deepseek.com；我们没有稳定 feed），
  feed 不落地，迁移的最大收益就是空中楼阁。
- 瘦身后的壳 ~150 行，未来若迁 Electron/Tauri，需要重写的面就是这一块 + 引导页原样复用——
  **壳越小，将来换壳越便宜**。这是「先瘦身、后门面」顺序成立的结构性理由。

## 6. 验收口径

- 后端既有测试零漂移（本轮触碰过 backend（history exists 字段与测试，子 agent 交付）与
  requirements.txt（引擎直依赖补钉 B5/B6）；当前基线 **570 passed / 4 skipped**，全绿）；
- 前端 tsc 0 错误、vitest 全绿（**73 项**）、build 通过（bootstrap JS 9.1KB / 主 chunk 隔离有 CI 守卫）；
- 真机冒烟：dev 形态 + **安装形态 e2e**（静默装 G 盘 → 首启真下载 → 引擎预热 →
  **真实合成音频产物落盘**）全通——见 `docs/DESKTOP_SHELL_UX_FINDINGS.md` 第二轮；
  真·干净虚拟机（无任何缓存，10GB 级下载）仍待 R4。
