# 像话 XiangHua · 桌面封装预览版

评估文档 `docs/DESKTOP_PACKAGING_EVALUATION.md` §10「运行时行为设计」的可运行示意。
**用途：体验封装后的启动/体检/下载向导/退出流程**，不是正式桌面版。

## 运行

双击 `像话预览版.bat`（或 `G:\Clone-youself\.venv\Scripts\python.exe desktop/preview/launcher.py`）。

## 什么是真的

| 环节 | 状态 |
|---|---|
| 单实例互斥（占位端口 7869） | 真实（重复启动弹窗提示） |
| 端口动态分配（7860-7868） | 真实（A4 行为演示；request_guard 本就放行任意回环端口） |
| 后端 = uvicorn 子进程，日志 `backend.log` | 真实（与正式版同构） |
| 环境体检 = `GET /api/environment` 的 doctor 行 | 真实（GPU/CUDA、ffmpeg、引擎根、torch 全部真查） |
| 本地资产分档盘点（底模/whisper/SenseVoice/训练工具链/kNN-VC/用户权重） | 真实文件检查 + 实际体积 |
| 关窗即退、后端随壳结束 | 真实 |

## 什么 是模拟的

- **资产下载向导**：三条进度条是演示动画（约 6 秒），不写盘、不联网；本机资产本就齐备，正式版此向导只在缺资产时出现（必需包 ≈9GB 断点续传，见评估 §10②）。
- **数据目录分离（A1）已实装（2026-11-23）**：`launcher.cs` 支持 `xianghua.conf` 的 `home=` 键设置 XIANGHUA_HOME——`.guangpu_webui/output` 等数据整体落数据根；dev 模式 conf 未设 home，行为仍为仓库布局。

## 依赖说明

- pywebview 6.2.1 以 `--no-deps` 装入 venv（uv 的 proxy-tools 0.1.0 sdist 无法在现代工具链构建），
  缺的 `proxy_tools` 由 `_vendor/proxy_tools/__init__.py` 本地桩补齐（BSD，Werkzeug 血统原样拷贝）。
- 窗口渲染走系统 WebView2（Win10/11 自带）；壳不可用时自动退化为浏览器模式。

## 已知预览限制

- 模型预热（约 28 秒）在后台进行，体检完成后即可进入界面，合成需等预热完成（与现有 WebUI 行为一致）。
- 若 7860 已被你自己的后端占用，预览版会自动改用 7861+，两个后端共存时注意 GPU 显存。
