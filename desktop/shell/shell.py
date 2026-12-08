"""像话 XiangHua · 瘦壳（方案步骤 5，docs/DESKTOP_SHELL_THIN_PLAN.md §2）。
职责：单实例互斥 → bootstrap 服务（迷你 FastAPI，引导期唯一 HTTP 面）→ 无边框引导窗
→ 进程生命周期；引导交互全在 Web 层。启动方式：`build.ps1 -Mode dev` 生成的 conf
（script=本文件、workdir=仓库根）或安装/便携包的 conf（script=app\shell.py）；
裸跑 `python desktop/shell/shell.py` 无 conf 时 workdir 回落脚本目录、只出兜底页。
打包与 launcher 同目录（app\）。纪律（spike S1 §3.1 实证）：禁 `from __future__ import
annotations`（注解字符串化 → FastAPI POST 全 422）；js_api 不把 Window 存公开属性
（0m 教训：get_functions 递归枚举会拖死注入线程，句柄只存 `_win`）；换窗先建新窗后销毁旧窗。
"""
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

PREVIEW_DIR = Path(__file__).resolve().parent   # 开发=desktop\shell；打包=app\
LOG_PATH = PREVIEW_DIR / "shell.log"

# proxy_tools vendor 桩：打包形态 app\_vendor，开发形态 desktop\preview\_vendor，两处择一
for _vendor in (PREVIEW_DIR / "_vendor", PREVIEW_DIR.parent / "preview" / "_vendor"):
    if _vendor.is_dir():
        sys.path.insert(0, str(_vendor))
        break

# bootstrap 共享模块：打包在本目录，开发在 desktop\shell；脚本目录已在 sys.path，去重再插
for _shell_dir in (PREVIEW_DIR, PREVIEW_DIR.parent / "shell"):
    if (_shell_dir / "bootstrap_config.py").is_file() and str(_shell_dir) not in sys.path:
        sys.path.insert(0, str(_shell_dir))
        break

# 壳的 fastapi/uvicorn 隔离库（打包形态 shell_libs\，与 site-packages 完全隔离——
# 后端首启装 requirements 时无论怎么改版本都碰不到壳已加载的 .pyd，B3 根治）。
# ISS 落在 {app}\shell_libs（exe 旁）；同目录方案保留兼容。
for _libs in (PREVIEW_DIR / "shell_libs", PREVIEW_DIR.parent / "shell_libs"):
    if _libs.is_dir():
        sys.path.insert(0, str(_libs))
        break

import bootstrap_assets  # noqa: E402
import bootstrap_config  # noqa: E402
import webview  # noqa: E402

def _shell_log(msg: str) -> None:
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except OSError:
        pass

CFG = bootstrap_config.resolve(PREVIEW_DIR, fallback_python=Path(sys.executable))
bootstrap_assets.configure(CFG, _shell_log)  # 下载器路径与日志宿主注入（同旧 launcher）

def acquire_single_instance():
    """占住固定回环端口即持有实例权（照抄 launcher：预览/便携版互斥）。"""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 7869))
        sock.listen(1)
        return sock
    except OSError:
        return None

def _start_bootstrap(dist_dir):
    """延迟导入 bootstrap_app（其缺失时本模块仍可 import/自测），daemon 线程起 uvicorn。
    create_app 契约（与实现方钉死）：create_app(cfg, log_hook, dist_dir) -> FastAPI，
    其内部后端子进程生命周期归它管，统一清理入口约定 app.state.shutdown()（可调用、幂等）。"""
    from bootstrap_app import create_app  # 延迟导入（契约见上）
    import uvicorn
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)  # ephemeral bind 探测空闲端口
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    app = create_app(CFG, _shell_log, dist_dir)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="bootstrap-uvicorn", daemon=True)
    thread.start()
    return app, server, thread, port

def _wait_http_ready(port: int, timeout: float = 10.0) -> bool:
    """主线程轮询首页直到 200（GUI 起来前服务必须先可用）。"""
    for _ in range(int(timeout * 4)):  # 250ms 一轮
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:  # noqa: BLE001 - 未就绪一律继续等
            pass
        time.sleep(0.25)
    return False

def _shutdown_bootstrap(app, server) -> None:
    """退出收尾：停 uvicorn；app.state.shutdown() 是 bootstrap_app 的统一清理约定
    （终止其后端子进程，幂等；未实现时容错跳过）。"""
    server.should_exit = True
    shutdown = getattr(app.state, "shutdown", None)
    if callable(shutdown):
        try:
            shutdown()
        except Exception as exc:  # noqa: BLE001 - 清理失败不阻断退出
            _shell_log(f"app.state.shutdown() 异常：{exc}")
    _shell_log("壳退出：bootstrap 服务与后端清理完成")

class ShellApi:
    """pywebview js_api：引导页经 window.pywebview.api.* 调用，方法全返回 dict。"""

    def __init__(self, bootstrap_port: int) -> None:
        self.bootstrap_port = bootstrap_port
        self._win = None   # 窗口句柄私有（0m 教训，见模块 docstring）
        _shell_log(f"js_api 初始化，bootstrap 端口 {bootstrap_port}")

    def _window(self):
        return self._win or (webview.windows[-1] if webview.windows else None)

    def dbg(self, msg: str) -> dict:
        _shell_log(f"[page] {msg}")  # 页面诊断探针：每步状态写回 shell.log
        return {"ok": True}

    def bridge_ok(self) -> dict:
        _shell_log("bridge_ok 被调用 —— JS 桥接已建立")
        return {"ok": True}

    def win_min(self) -> dict:
        w = self._window()
        if w is not None: w.minimize()
        return {"ok": True}

    def win_close(self) -> dict:
        w = self._window()
        if w is not None: w.destroy()
        return {"ok": True}

    def resize_to(self, width: int, height: int) -> dict:
        """无边框窗边缘缩放：JS 热区驱动，钳制在最小尺寸内。"""
        w = self._window()
        if w is None: return {"ok": False}
        try:
            w.resize(max(1024, int(width)), max(700, int(height)))
        except Exception:  # noqa: BLE001 - 缩放失败不影响主流程
            pass
        return {"ok": True}

    def enter_app(self, url: str) -> dict:
        """同窗导航进正式 WebUI（用户反馈：不要弹新窗，沿用原桌面窗口）。
        url 只接受 http://127.0.0.1:<port>/ 前缀（/enter 返回的真实后端地址），防任意导航。
        桥在同窗跨源导航后由 pywebview 重注入（spike S1 实证，0ms 可用）；
        应用窗的标题栏/关闭由主前端在壳内运行时自渲染（DesktopTitlebar）。"""
        if not (isinstance(url, str) and url.startswith("http://127.0.0.1:")
                and url[17:].split("/", 1)[0].isdigit()):
            _shell_log(f"enter_app 拒绝非本机地址：{url!r}")
            return {"ok": False, "error": "仅允许导航到本机 127.0.0.1 地址"}
        w = self._window()
        if w is None:
            return {"ok": False, "error": "窗口不存在"}
        try:
            w.load_url(url)
        except Exception as exc:  # noqa: BLE001 - 导航失败必须可见
            _shell_log(f"enter_app 导航失败：{exc}")
            return {"ok": False, "error": f"导航失败：{exc}"}
        _shell_log(f"enter_app：同窗导航至 {url}")
        return {"ok": True}

def main() -> int:
    try:  # 每次启动截断壳日志（照旧）
        open(LOG_PATH, "w", encoding="utf-8").close()
    except OSError:
        pass
    # 保引用：sock 若无人持有会被 GC 回收 → 互斥端口立即关闭、双开保护失效
    # （UX 冒烟实测：7869 在启动数秒后即关闭）。旧 launcher 用 mutex= 存引用，此处同。
    mutex = acquire_single_instance()
    if mutex is None:
        try:  # 单实例互斥命中：弹窗提示（照抄 launcher）
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, "像话已在运行（可将已有窗口切到前台）。", "像话 XiangHua", 0x40)
        except Exception:  # noqa: BLE001
            print("像话已在运行。")
        return 0
    # 前端 dist 随包且含引导页时交给 bootstrap 后端静态服务；否则走其后端 fallback 页
    dist = CFG.workdir / "frontend" / "dist"
    dist_dir = dist if (dist / "bootstrap.html").is_file() else None
    try:
        app, server, thread, port = _start_bootstrap(dist_dir)
    except Exception as exc:  # noqa: BLE001
        _shell_log(f"bootstrap 服务启动失败：{exc}")
        print(f"[shell] bootstrap 服务启动失败：{exc}（需 fastapi/uvicorn + bootstrap_app.py 同目录）")
        return 1
    _shell_log(f"bootstrap 服务 :{port}，dist_dir={dist_dir}，数据根 {CFG.data_home}")
    if not _wait_http_ready(port):
        server.should_exit = True
        msg = f"bootstrap 首页 10 秒未就绪，请查看 {LOG_PATH}（确认 fastapi/uvicorn 可用）"
        _shell_log(msg); print(f"[shell] {msg}")
        return 1
    api = ShellApi(port)
    try:
        # 引导窗：无边框 + 官方 drag-region + JS 边缘热区（参数同旧向导窗）
        window = webview.create_window(
            "像话 XiangHua · 首启引导", url=f"http://127.0.0.1:{port}/", js_api=api,
            width=1320, height=860, min_size=(1024, 700), frameless=True,
            easy_drag=False, resizable=True,
        )
        api._win = window
        webview.start(lambda *_a: _shell_log("GUI 循环已启动，引导页加载中"))  # 回调只做轻活
    except Exception as exc:  # noqa: BLE001  壳失败 → 浏览器兜底（照旧 launcher）
        print(f"[shell] 桌面壳不可用（{exc}），退化为浏览器模式：http://127.0.0.1:{port}/")
        import webbrowser; webbrowser.open(f"http://127.0.0.1:{port}/")
        try:
            # 后端子进程生命周期在 bootstrap_app 内部；以服务线程存活为信号保持进程，Ctrl+C 退出
            while thread.is_alive():
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    finally:
        _shutdown_bootstrap(app, server)
        print("[shell] 已退出，后端进程结束。")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
