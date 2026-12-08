"""bootstrap 迷你后端（瘦壳方案步骤 3，docs/DESKTOP_SHELL_THIN_PLAN.md §2/§2.1）。

依赖缺失时瘦壳（shell.py）把窗口指向本模块：引导期唯一 HTTP 面——
依赖安装、资产下载、状态轮询、拉起正式后端。前端（Vue 引导页）轮询
status（500ms–1s），「是否就绪」真相源收敛到这里一份。

逻辑平移自 desktop/legacy/app_launcher_v2.py（旧壳已退役；行为保持，接线由模块级
常量改为 BootstrapRuntime 实例状态）：
  * 依赖引导：_DEPS 状态机 / deps_missing / deps_probe_async / _bootstrap_deps；
  * 后端管理：_probe_backend / pick_port / start_backend / wait_backend / check_environment。

实现规范（spike S1 实测教训，见方案 §3.1，违反即 POST 全 422）：
  * 本文件**不用** `from __future__ import annotations`——注解字符串化后
    FastAPI 按模块全局解析失败，会把参数降级成 query 参数；
  * fastapi 全件在模块顶层导入；
  * 不 import pywebview（纯 HTTP 模块，壳进程内以 uvicorn 线程宿主）。
"""

import html
import importlib.util
import json
import os
import secrets
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

import bootstrap_assets
from bootstrap_config import ShellConfig

BACKEND_PORT_HINTS = range(7860, 7869)
TORCH_INDEX = "https://download.pytorch.org/whl/cu126"
PYPI_MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"
PYPI_OFFICIAL = "https://pypi.org/simple"

#: 依赖探测清单（与旧 launcher 一致：缺包/坏包都算缺失）
DEPS_MODULES = ("fastapi", "uvicorn", "torch", "soundfile", "librosa")

_DEPS_ERR = "依赖包体损坏且修复失败"

#: dist 缺失时的最小可用页：绝不能让 "/" 500，否则壳开窗即白屏无门。
_FALLBACK_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>像话 · 引导</title></head>
<body style="font-family: system-ui, sans-serif; max-width: 760px; margin: 40px auto; padding: 0 16px; color: #222;">
  <h1>引导界面构建缺失</h1>
  <p>未找到前端引导页构建产物（bootstrap.html）。依赖安装与资产下载接口仍然可用，
     请按 docs/DESKTOP_SHELL_THIN_PLAN.md §4 步骤 4 构建前端后重试。</p>
  <h2>当前状态（/api/bootstrap/status）</h2>
  <pre style="background:#f6f6f6; padding:12px; overflow:auto; border-radius:6px;">__STATUS__</pre>
</body>
</html>"""


def _probe_modules() -> list[str]:
    """依赖**存在性**探测：返回缺失模块清单（不执行模块代码）。

    2026-11-30 审计：此前这里 `__import__`，启动即把 torch 拉进壳进程——既违背
    「引导期只做 HTTP/文件操作」的纪律（旧壳注释记录过 import 链在窗口创建前
    启动会饿死 GUI 线程），也让壳多背一份 torch 内存。改为 `find_spec`（不执行
    模块代码、不 import torch），首次判断廉价到可以在后台线程直接跑。
    包体**是否真能 import** 由安装收尾的 `deps_fresh_check`（全新子进程，B7）
    验证——那才是用户将要得到的真实结果。
    """
    missing: list[str] = []
    for name in DEPS_MODULES:
        try:
            found = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):  # 父包缺失/路径损坏
            found = False
        if not found:
            missing.append(name)
    return missing


class BootstrapRuntime:
    """deps 状态机 + 后端子进程管理。每个 create_app 一份，互不串扰。"""

    #: 最小进入条件：运行环境 fresh 通过 + 引擎就绪 + 读回模型就绪；
    #: 转写(whisper)/ffmpeg 为可选件（进入后可补，语义见 docs/DESKTOP_SHELL_UX_FINDINGS.md）。
    #: 注意：必须在资产清单里**存在且 present**——engine_repo 没配时引擎项整行不出现，
    #: 不能因为"没有可检查的项"就放行（2026-12-01 审查 P1）。
    ENTER_REQUIRED = ("engine", "sensevoice")

    #: 后端连续拉起失败多少次后，用全新子进程复核依赖包体（find_spec 全在 ≠ 能 import）。
    FRESH_CHECK_AFTER_FAILURES = 3
    #: 探测连续失败多少次后放弃复用/重置端口。
    PROBE_FAILURES_BEFORE_RESET = 5

    def __init__(self, cfg: ShellConfig, log_hook=None) -> None:
        self.cfg = cfg
        self.log_hook = log_hook
        # -- 依赖引导状态机（_DEPS 平移）--
        self.deps = {"stage": "idle", "ok": None, "lines": deque(maxlen=14), "error": ""}
        self.deps_lock = threading.Lock()
        # import 期探测快照：None = 检测中（后台预热未出结果）
        self.deps_snapshot: dict[str, list[str] | None] = {"missing": None}
        # -- 后端状态 --
        self.port: int | None = None      # 一经确定不再改（复用或本进程拉起）
        self.url: str | None = None
        self.proc = None                  # subprocess.Popen | None
        self.owned = False                # 后端是否本进程拉起（False = 复用外部活后端）
        self.spawn_failures = 0           # 连续拉起失败计数（上限防风暴，e2e 实测教训）
        self.probe_failures = 0           # 就绪探测连续失败计数（复用后端失联复位用）
        self.backend_error = ""
        self.backend_lock = threading.Lock()
        # -- 依赖包体复核（后端反复起不来时才跑，结果缓存）--
        self.fresh_state = "idle"         # idle / running / ok / failed
        # -- 引导期一次性动作 --
        self.auto_resumed = False         # 上次会话的 .part 残片只自动续传一次
        # -- 引导期 API token（浏览器首次 GET 带 ?t= → 后端种 cookie）--
        self.api_token = secrets.token_urlsafe(24)
        # -- 总进度聚合（speed 差分状态）--
        self._agg_lock = threading.Lock()
        self._agg_prev: tuple[float, float] | None = None
        self._speed_mbps: float | None = None
        self._agg_updated = 0.0

    def _log(self, msg: str) -> None:
        if self.log_hook is None:
            return
        try:
            self.log_hook(msg)
        except Exception:  # noqa: BLE001 - 日志宿主故障不拖垮引导
            pass

    # ------------------------------------------------ 依赖引导（launcher 平移）

    def deps_missing(self) -> list[str]:
        """缺失模块清单。首次调用做存在性探测（find_spec，不执行模块代码），
        引导完成后（stage=done）强制重算一次。"""
        if self.deps_snapshot["missing"] is None or self.deps["stage"] == "done":
            missing = _probe_modules()
            self.deps_snapshot["missing"] = missing
        return self.deps_snapshot["missing"]

    def deps_probe_async(self) -> None:
        """后台预热依赖检测：find_spec 很快，放后台只为不阻塞首屏请求（秒开引导页）。"""
        threading.Thread(target=self.deps_missing, daemon=True).start()

    def _stream_into(self, proc: subprocess.Popen, sink: deque) -> int:
        """子进程输出逐行截断进日志环形缓冲（-160 字符，防单行爆屏）。"""
        for raw in iter(proc.stdout.readline, ""):
            line = (raw or "").rstrip()
            if line:
                sink.append(line[-160:])
        proc.stdout.close()
        return proc.wait()

    def deps_fresh_check(self) -> tuple[bool, str]:
        """在**全新子进程**里 import 全部依赖模块。

        不能用进程内探测收尾：壳进程启动时已 import fastapi/pydantic 等（bootstrap
        自身依赖），sys.modules 缓存会让 `__import__` 永远成功——磁盘上的包体即使
        已被 requirements 降级安装搞坏（e2e 实测 pydantic_core 损坏、dist-info 丢失），
        进程内探测也发现不了，而新起的进程（后端）一 import 就炸。fresh 子进程
        看到的才是用户将要得到的。"""
        code = "import importlib\n" + "".join(
            f"importlib.import_module({name!r})\n" for name in DEPS_MODULES
        ) + "print('DEPS_OK')\n"
        try:
            proc = subprocess.run(
                [str(self.cfg.python_exe), "-c", code], capture_output=True,
                text=True, timeout=600,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:  # noqa: BLE001 - 探针本身失败按未通过处理
            return False, f"依赖验证子进程异常：{exc}"
        if proc.returncode != 0 or "DEPS_OK" not in (proc.stdout or ""):
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            return False, detail[-1][:200] if detail else f"rc={proc.returncode}"
        return True, ""

    def bootstrap_deps(self) -> None:
        """依赖安装主体：① torch cu126（官方 PyTorch 源，先装避免 requirements
        解析拉到 CPU 构建）→ ② requirements.txt（清华镜像败退官方源）。"""
        with self.deps_lock:
            if self.deps["stage"] == "running":
                return
            self.deps["stage"] = "running"
            self.deps["lines"].clear()
            self.deps["error"] = ""
            self.fresh_state = "idle"   # 重装后允许再次复核
        try:
            if not self.cfg.uv_exe.is_file():
                raise RuntimeError(f"未找到 uv.exe：{self.cfg.uv_exe}")
            torch_cmd = [
                str(self.cfg.uv_exe), "pip", "install", "--python", str(self.cfg.python_exe),
                "torch==2.6.0", "torchaudio==2.6.0", "--index-url", TORCH_INDEX,
            ]
            with self.deps_lock:
                self.deps["lines"].append("$ uv pip install torch==2.6.0 (cu126) …")
            proc = subprocess.Popen(
                torch_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            rc = self._stream_into(proc, self.deps["lines"])
            if rc != 0:
                raise RuntimeError(f"torch 安装失败（rc={rc}），见日志")
            # ② 其余依赖（镜像优先，失败换官方源重试一次）
            reqs = self.cfg.workdir / "requirements.txt"
            for index in (PYPI_MIRROR, PYPI_OFFICIAL):
                reqs_cmd = [
                    str(self.cfg.uv_exe), "pip", "install", "--python", str(self.cfg.python_exe),
                    "-r", str(reqs), "--index-url", index,
                ]
                with self.deps_lock:
                    self.deps["lines"].append("$ uv pip install -r requirements.txt …")
                proc = subprocess.Popen(
                    reqs_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                rc = self._stream_into(proc, self.deps["lines"])
                if rc == 0:
                    break
                with self.deps_lock:
                    self.deps["lines"].append(f"退出码 {rc}（index={index}），换源重试…")
            # wheelhouse：随包分发的预编译 wheel（eunjeon/pyopenjtalk/jieba-fast 等无
            # cp310-win wheel 的包，B6）——装完 requirements 后本地安装，零网络零编译
            wheelhouse = self.cfg.workdir / "wheelhouse"
            if wheelhouse.is_dir() and any(wheelhouse.glob("*.whl")):
                whl_cmd = [
                    str(self.cfg.uv_exe), "pip", "install", "--python", str(self.cfg.python_exe),
                    *(str(p) for p in sorted(wheelhouse.glob("*.whl"))),
                ]
                with self.deps_lock:
                    self.deps["lines"].append("$ uv pip install wheelhouse …")
                proc = subprocess.Popen(
                    whl_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                rc = self._stream_into(proc, self.deps["lines"])
                if rc != 0:
                    with self.deps_lock:
                        self.deps["lines"].append(f"wheelhouse 安装失败（rc={rc}）")
            # 引导刚完成：清除 import 期记忆化的陈旧清单，强制重算一次
            self.deps_snapshot["missing"] = None
            still = self.deps_missing()
            # fresh 子进程验证（防 sys.modules 缓存假阴性，e2e 实测教训）；
            # 未通过则修复重装一轮（镜像优先）：包体损坏靠重装自愈
            fresh_ok, fresh_err = self.deps_fresh_check()
            if not fresh_ok:
                with self.deps_lock:
                    self.deps["lines"].append(f"fresh 验证未过（{fresh_err}），修复重装…")
                for index in (PYPI_MIRROR, PYPI_OFFICIAL):
                    fix_cmd = [
                        str(self.cfg.uv_exe), "pip", "install", "--python", str(self.cfg.python_exe),
                        "--reinstall", "-r", str(reqs), "--index-url", index,
                    ]
                    proc = subprocess.Popen(
                        fix_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True, encoding="utf-8", errors="replace",
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    rc = self._stream_into(proc, self.deps["lines"])
                    if rc == 0:
                        break
                fresh_ok, fresh_err = self.deps_fresh_check()
                still = self.deps_missing() if fresh_ok else still
            with self.deps_lock:
                self.deps["ok"] = not still and fresh_ok
                self.deps["stage"] = "done"
                if not fresh_ok:
                    self.deps["error"] = f"依赖包体损坏且修复失败：{fresh_err}"
                elif still:
                    self.deps["error"] = "仍缺：" + ", ".join(still)
                self.deps["lines"].append(
                    "运行环境就绪。" if (not still and fresh_ok) else (self.deps["error"] or _DEPS_ERR))
        except Exception as exc:  # noqa: BLE001 - 安装失败必须落进状态机而非崩线程
            with self.deps_lock:
                self.deps["stage"] = "done"
                self.deps["ok"] = False
                self.deps["error"] = str(exc)
                self.deps["lines"].append(f"错误：{exc}")

    def bootstrap_deps_async(self) -> None:
        threading.Thread(target=self.bootstrap_deps, daemon=True).start()

    def deps_payload(self) -> dict:
        with self.deps_lock:
            payload = {
                "stage": self.deps["stage"],
                "ok": self.deps["ok"],
                "lines": list(self.deps["lines"]),
                "error": self.deps["error"],
            }
        missing = self.deps_snapshot["missing"]
        payload["missing"] = list(missing or [])
        payload["pending"] = missing is None
        return payload

    # ------------------------------------------------ 后端管理（launcher 平移）

    def probe_url(self, port: int) -> str:
        """就绪探测地址。

        后端对 GET 不校验 token（token 只约束 /api、/v1 的写方法），这里仍带上
        ``?t=`` 只为兼容"实现收紧后也认 GET"的情况——未知 query 参数后端一律忽略。
        """
        url = f"http://127.0.0.1:{port}/api/overview"
        if self.api_token:
            url += "?" + urllib.parse.urlencode({"t": self.api_token})
        return url

    def probe_backend(self, port: int, timeout: float = 2.5) -> bool:
        """GET /api/overview 能取回 JSON 即认定活后端。"""
        try:
            with urllib.request.urlopen(self.probe_url(port), timeout=timeout) as resp:
                json.loads(resp.read().decode("utf-8"))
                return True
        except Exception:  # noqa: BLE001 - 拒连/超时/非 JSON 都按无后端处理
            return False

    def _bind_port(self, port: int, attempts: int = 1) -> bool:
        """端口是否能 bind（刚结束的进程可能还没放开监听，允许小步重试）。"""
        for i in range(max(1, attempts)):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                try:
                    s.bind(("127.0.0.1", port))
                    return True
                except OSError:
                    if i + 1 < attempts:
                        time.sleep(0.25)
        return False

    def pick_port(self) -> tuple[int, bool] | None:
        """先探测 7860 是否有可接管的活后端，否则 7860-7868 择空端口。
        返回 (端口, 是否复用)；全占且无活后端返回 None。

        **token 模式下绝不复用**：token 每次启动新生成，复用来的旧后端不认这个
        token，进入后所有写操作（POST/PUT）都会 403（data-integrity 契约：
        token 只校验 /api、/v1 的非 GET，GET 探测照样 200，所以仅靠探测发现不了
        这个不匹配）。7860 上的活后端按「上次会话崩溃留下的孤儿」处理：尽力结束
        并接管端口，结束不了就顺延到下一个空端口自己拉起。
        """
        if self.probe_backend(7860):
            if not self.api_token:
                return 7860, True
            self._log("7860 有上次会话遗留的后端：token 不同无法复用，尝试接管端口")
            reclaimed = self._kill_port_listener(7860)
            if reclaimed:
                self._log("已结束遗留后端，接管 7860")
            else:
                self._log("遗留后端未能结束，顺延使用下一个空端口")
            if self._bind_port(7860, attempts=12 if reclaimed else 1):
                return 7860, False
        for port in BACKEND_PORT_HINTS:
            if self._bind_port(port):
                return port, False
        return None

    def backend_command(self, port: int) -> list[str]:
        return [
            str(self.cfg.python_exe), "-m", "uvicorn", "backend.app:app",
            "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
        ]

    def backend_env(self) -> dict:
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        # 引导期 token：浏览器首次 GET /?t=<token> 时后端种 cookie，之后写操作才算授权
        # （未设该 env 时后端行为不变，见 data-integrity 契约）。
        if self.api_token:
            env["XIANGHUA_API_TOKEN"] = self.api_token
        if self.cfg.bin_dir.is_dir():  # 随包/首启下载的 ffmpeg 优先（A3 轻量实现）
            env["PATH"] = f"{self.cfg.bin_dir};{env.get('PATH', '')}"
        return env

    def start_backend(self, port: int) -> subprocess.Popen:
        """拉起正式后端子进程；stdout/stderr 追加到 preview_dir/backend.log。"""
        log_path = self.cfg.preview_dir / "backend.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log = open(log_path, "ab")
        try:
            return subprocess.Popen(
                self.backend_command(port), cwd=str(self.cfg.workdir),
                env=self.backend_env(), stdout=log, stderr=log,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        finally:
            log.close()  # 子进程已继承句柄，父进程副本即关无碍（追加语义不变）

    def wait_backend(self, port: int, deadline: float = 90) -> tuple[bool, str]:
        end = time.monotonic() + deadline
        while time.monotonic() < end:
            if self.probe_backend(port):
                return True, "后端就绪（/api/overview 200）"
            time.sleep(0.6)
        return False, "后端启动超时（见 backend.log）"

    def ensure_backend(self) -> None:
        """端口未定时：探测复用或择空端口拉起（幂等，锁内执行）。"""
        with self.backend_lock:
            if self.port is not None:
                return
            picked = self.pick_port()
            if picked is None:
                self.backend_error = "无可用端口（7860-7868 均被占用且无活后端）"
                return
            port, reused = picked
            self.port = port
            if reused:
                self.owned = False
                self._log(f"复用活后端：127.0.0.1:{port}")
                return
            self.owned = True
            try:
                self.proc = self.start_backend(port)
                self._log(f"后端子进程已拉起：127.0.0.1:{port}")
            except Exception as exc:  # noqa: BLE001 - 拉起失败落状态，不让请求 500
                self.owned = False
                self.port = None
                self.backend_error = f"后端拉起失败：{exc}"

    def shutdown(self) -> None:
        """终止后端（关窗即退出并结束后端的承诺）：
        * owned：terminate 自己拉起的子进程（幂等）；
        * 复用（非 owned）：按端口找到监听进程并结束——桌面语义下复用只是避免
          双开，不是豁免清理（UX 实测：复用后端在关窗后存活 = 退出不干净 + 10GB
          内存滞留）。bootstrap 自己监听的端口不在清理范围（只处理后端端口）。
        """
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        elif self.owned is False and self.port is not None:
            self._kill_port_listener(self.port)

    def _is_own_backend(self, proc) -> bool:
        """只认「本安装自己拉起的后端」：命令行是 backend.app 且工作目录等于本安装的 workdir。

        7860 是业内最常见的默认端口（Stable Diffusion WebUI、各种 Gradio 服务都在用它），
        所以只凭「进程名里含 python」就结束监听者会误杀用户别的程序。真后端必须同时
        满足两条：uvicorn 起来的 backend.app:app，且 cwd 就是本安装的 app 目录。
        """
        import os

        try:
            cmdline = " ".join(proc.cmdline())
        except Exception:  # noqa: BLE001 - 读不到命令行按“不是我们的”处理
            return False
        if "backend.app:app" not in cmdline:
            return False
        try:
            return os.path.normcase(str(proc.cwd())) == os.path.normcase(str(self.cfg.workdir))
        except Exception:  # noqa: BLE001
            return False

    def _kill_port_listener(self, port: int) -> bool:
        """结束正在监听 port 的**本安装后端**（自己除外）。返回是否有进程被终止。"""
        import os

        try:
            import psutil
        except ImportError:
            return False
        killed = False
        me = os.getpid()
        try:
            for conn in psutil.net_connections(kind="tcp"):
                if conn.status != psutil.CONN_LISTEN or conn.laddr is None:
                    continue
                if conn.laddr.port != port or not conn.pid or conn.pid == me:
                    continue
                try:
                    victim = psutil.Process(conn.pid)
                    if "python" not in victim.name().lower():
                        continue  # 只杀 python 后端，绝不误伤无关监听者
                    if not self._is_own_backend(victim):
                        # 端口上的 python 不是本安装的后端（例如用户的 SD-WebUI）：
                        # 宁可顺延端口也不能杀掉别人的服务。
                        self._log(
                            f"端口 {port} 的监听者是外部 python 进程（非本安装后端），不结束它"
                        )
                        continue
                    victim.terminate()
                    try:
                        victim.wait(timeout=10)
                    except psutil.TimeoutExpired:
                        victim.kill()
                    killed = True
                except psutil.NoSuchProcess:
                    continue
        except Exception as exc:  # noqa: BLE001 - 清理失败只记日志
            self._log(f"端口 {port} 清理异常：{exc}")
        return killed

    def check_environment(self, port: int) -> list[dict[str, str]]:
        """doctor 体检行（后端 /api/environment）。bootstrap 契约暂不消费，
        自 launcher 平移保留，避免体检逻辑散落回旧壳。"""
        rows: list[dict[str, str]] = []
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/environment", timeout=30
            ) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for row in data.get("rows", []):
                rows.append({"name": str(row.get("name", "?")),
                             "status": "ok" if row.get("status") == "ok" else "bad",
                             "detail": str(row.get("message", ""))})
        except Exception as exc:  # noqa: BLE001
            rows.append({"name": "doctor 体检", "status": "bad", "detail": f"请求失败：{exc}"})
        return rows

    # ------------------------------------------------ 契约组装

    def backend_payload(self) -> dict:
        """后端状态（引导页唯一真相源）：ready + 端口 + **失败原因**。

        此前只回 {ready, port, url}：后端反复起不来时页面全绿、进入按钮永远灰、
        却没有任何一个字段能解释——用户无路可走（2026-12-01 审查 P1）。
        """
        ready = False
        if self.port is not None:
            ready = self.probe_backend(self.port, timeout=1.0)
        if self.port is not None:
            if ready:
                self.probe_failures = 0
            else:
                self._note_probe_failure()
        spawn_failures = self.spawn_failures
        error = self.backend_error
        starting = False
        if not error and self.port is not None and not ready:
            if self.owned and self.proc is not None and self.proc.poll() is not None:
                error = "后端子进程已退出（见 backend.log）"
            elif spawn_failures >= self.PROBE_FAILURES_BEFORE_RESET:
                error = "后端多次启动失败（见 backend.log，可点「重试启动后端」）"
            else:
                starting = True   # 首次加载 10-20 秒，这不是失败
        return {
            "ready": ready, "port": self.port, "url": self.url,
            "error": error, "starting": starting, "spawn_failures": spawn_failures,
        }

    def _note_probe_failure(self) -> None:
        """就绪探测连续失败：复用的后端（非本进程拉起）失联时复位，走正常拉起。"""
        with self.backend_lock:
            if self.owned:
                return  # 自己拉起的进程由 _reset_if_dead 按进程存活判定
            self.probe_failures += 1
            if self.probe_failures < self.PROBE_FAILURES_BEFORE_RESET:
                return
            self._log(f"复用的后端连续 {self.probe_failures} 次探测失败：复位并重新拉起")
            self.probe_failures = 0
            self.port = None
            self.proc = None
            self.owned = False
            self.spawn_failures = 0

    def retry_backend(self) -> dict:
        """人工「重试启动后端」：清掉失败计数与端口，让下一轮 status 重新拉起。

        后端子进程已死（或复位后端口为空）才允许重试；活着就只清错误文本，
        避免把正在推理/预热的后端干掉。
        """
        with self.backend_lock:
            proc = self.proc
            alive = proc is not None and proc.poll() is None
            if not alive:
                self.port = None
                self.proc = None
                self.owned = False
            self.spawn_failures = 0
            self.probe_failures = 0
            self.fresh_state = "idle"
            self.backend_error = ""
            self.url = None
        if self.deps_snapshot["missing"] == [] and not alive:
            with self.deps_lock:
                deps_ok = self.deps["ok"]
            if deps_ok is not False:
                self.ensure_backend()
        return self.backend_payload()

    def _reset_if_dead(self) -> None:
        """后端子进程已退出 → 重置端口允许重新拉起（否则引导页永久死路：
        status 只在 port is None 时拉起，e2e 实测缺陷）。
        连续失败达 5 次停止重试（防 status 轮询驱动无限拉起风暴），转人工排查。"""
        with self.backend_lock:
            if self.port is None or not self.owned:
                return
            if self.proc is None or self.proc.poll() is None:
                if self.proc is not None:
                    self.spawn_failures = 0   # 活着：清零
                return
            if self.spawn_failures >= 5:
                return  # 保持死态 + 错误信息外露，不再拉起
            self.spawn_failures += 1
            self._log(f"检测到后端子进程已退出（第 {self.spawn_failures} 次），重试拉起")
            if self.spawn_failures >= self.FRESH_CHECK_AFTER_FAILURES:
                # find_spec 全在也可能 import 不了（包体损坏/被改版本）：
                # 起一次全新子进程复核，结论写进 deps.error 供页面显示
                self.fresh_check_async()
            self.port = None
            self.proc = None

    def fresh_check_async(self) -> None:
        """后端反复起不来时，后台跑一次 deps_fresh_check（结果缓存，只跑一次）。"""
        with self.deps_lock:
            if self.fresh_state in ("running", "ok", "failed"):
                return
            self.fresh_state = "running"
        threading.Thread(target=self._fresh_check_worker, daemon=True).start()

    def _fresh_check_worker(self) -> None:
        try:
            ok, err = self.deps_fresh_check()
        except Exception as exc:  # noqa: BLE001 - 复核本身失败按未通过处理
            ok, err = False, f"复核子进程异常：{exc}"
        with self.deps_lock:
            self.fresh_state = "ok" if ok else "failed"
            if not ok:
                self.deps["stage"] = "done"
                self.deps["ok"] = False
                self.deps["error"] = f"运行环境包体损坏：{err}（点「重试下载安装」修复）"
                self.deps["lines"].append(f"fresh 复核未过：{err}")
            else:
                self.deps["lines"].append("fresh 复核通过：依赖包体可正常 import")

    # -- 总进度聚合（引导页数据呈现：波形/环/极简列表共用一份真相）--

    def enter_blockers(self, assets: list[dict], deps: dict, backend_ready: bool) -> list[str]:
        """进入被谁挡住（中文、可行动）。空列表 = 可以进入。

        必需项必须**在清单里且 present**：engine_repo 没配时引擎项整行不出现，
        `all(... if key in ENTER_REQUIRED)` 对空集恒真会直接放行（审查 P1）。
        """
        blockers: list[str] = []
        by_key = {it["key"]: it for it in assets}
        for key in self.ENTER_REQUIRED:
            it = by_key.get(key)
            if it is None:
                if key == "engine":
                    blockers.append(
                        "引擎下载源未配置（xianghua.conf 缺少 engine_repo），无法下载引擎")
                else:
                    blockers.append(f"资产清单缺少 {key} 项")
                continue
            label = str(it.get("label") or key)
            if it.get("ok") is False:
                blockers.append(f"{label} 上次下载失败，需要重试")
            elif not it.get("present"):
                blockers.append(f"{label} 尚未就绪")
        if deps.get("ok") is not True:
            if deps.get("error"):
                blockers.append(f"运行环境未就绪：{deps['error']}")
            else:
                blockers.append("运行环境未就绪")
        if not backend_ready:
            blockers.append("后端未就绪")
        return blockers

    def aggregate_payload(self, backend: dict | None = None) -> dict:
        """总量/速度/ETA/各项归一——assets 展平 + deps 折叠为"运行环境"一项。"""
        assets = bootstrap_assets.dl_status()
        deps = self.deps_payload()
        # 依赖安装没有字节数：以阶段近似（idle 0% / running 50% / done+ok 100%）
        dep_item = {
            "key": "deps", "label": "运行环境",
            "present": deps["ok"] is True, "stage": deps["stage"],
            "ok": deps["ok"], "got": 0, "total": 0,
            "note": deps["error"] or "深度学习运行时（torch 等）",
            "error": deps["error"],
        }
        items = [dep_item] + assets
        total = 0.0
        done = 0.0
        for it in items:
            t, g = float(it.get("total") or 0), float(it.get("got") or 0)
            if t > 0:
                total += t
                done += min(g, t)
            elif it.get("present") or (it.get("stage") == "done" and it.get("ok")):
                pass  # 无字节数且已就绪：不计入总量（deps 用阶段占比单独计权）
        # deps 无字节：按 6.0GB 估计权重参与总量与占比（仅展示用）
        DEPS_WEIGHT = 6.0 * (1024 ** 3)
        dep_ratio = 0.0
        if deps["stage"] == "running":
            dep_ratio = 0.5
        elif deps["stage"] == "done" and deps["ok"] is True:
            dep_ratio = 1.0
        elif deps.get("present"):
            dep_ratio = 1.0
        total += DEPS_WEIGHT
        done += DEPS_WEIGHT * dep_ratio
        pct = round(done / total * 100, 1) if total else 0.0
        # 速度：两次 status 间 done 字节差分（5-10s 轮询下平滑可用）
        now = time.monotonic()
        speed = self._speed_mbps
        with self._agg_lock:
            prev = self._agg_prev
            if prev is not None and now > prev[0]:
                delta = done - prev[1]
                if delta > 0:
                    inst = delta / (now - prev[0]) / (1024 * 1024)
                    self._speed_mbps = speed = round(inst, 1) if inst > 0.05 else 0.0
                    self._agg_updated = now
                elif now - self._agg_updated > 5:
                    # 5 秒没有任何新字节：速度清零，别让界面挂着一个假速度/假 ETA
                    # （下载停滞时用户会一直看到「1.6 MB/s · 还需约 40 分钟」）。
                    self._speed_mbps = speed = None
            self._agg_prev = (now, done)
        eta = None
        if speed and speed > 0 and pct < 100:
            eta = round((total - done) / (speed * 1024 * 1024) / 60)
        backend = backend or self.backend_payload()
        blockers = self.enter_blockers(assets, deps, backend["ready"])
        # 必需项缺失/失败时 pct 不得报 100（两种形态：引擎失败但 total=0 不计入
        # 分母；engine_repo 空导致引擎项整行不存在）。否则大标题会与红色失败行打架。
        if blockers and pct >= 100.0:
            pct = 99.0
        return {
            "pct": pct, "done_bytes": int(done), "total_bytes": int(total),
            "speed_mbps": speed or None, "eta_min": eta,
            "enter_ready": not blockers,
            "blockers": blockers,
            "free_bytes": bootstrap_assets.free_bytes(self.cfg.data_home),
            "items": items,
        }

    def auto_resume_assets(self) -> None:
        """引导期一次：上次会话下到一半（有 .part 残片）的资产自动续传。

        副标题承诺「下次开机从断点继续」，此前必须人工点「下载」——引擎还可能
        因为旧判据被显示成已就绪而根本没有下载入口（2026-12-01 审查）。
        """
        if self.auto_resumed:
            return
        self.auto_resumed = True
        try:
            keys = bootstrap_assets.resume_candidates()
        except Exception as exc:  # noqa: BLE001 - 扫描失败不拖垮引导页
            self._log(f"断点续传扫描失败：{exc}")
            return
        for key in keys:
            self._log(f"发现 {key} 的下载残片，自动续传")
            bootstrap_assets.dl_start(key)

    def status_payload(self) -> dict:
        snapshot = self.deps_snapshot["missing"]
        # 环境本来就齐的机器（如复用 .venv）：探测返回空缺失且状态未定 → 直接记为
        # 就绪。否则 deps 永远停在 idle/None，引导页"待安装"无按钮、进入按钮永远
        # 灰（UX 实测：use 实例死锁）。包体是否真能 import 由「后端反复起不来时
        # 的 fresh 复核」兜底（status 每轮起子进程太重）。
        if snapshot is not None and not snapshot:
            with self.deps_lock:
                if self.deps["stage"] not in ("running", "done") and self.deps["ok"] is None:
                    self.deps["stage"] = "done"
                    self.deps["ok"] = True
                    self._log("依赖本就齐全：直接记为就绪（跳过安装）")
        # 旧 status() 的按需拉起语义：依赖齐（探测非进行中且无缺失）且后端未定 → 自动拉起。
        # 闸门：fresh 验证失败（ok=False）时绝不拉起——进程内探测对已缓存模块是假阴性
        # （e2e 实测：拉起风暴 12 次，backend.log 刷屏）。
        if snapshot is not None and not snapshot:
            with self.deps_lock:
                deps_ok = self.deps["ok"]
            if deps_ok is not False:
                self.auto_resume_assets()   # 断点续传只自动跑一次
                self._reset_if_dead()
                self.ensure_backend()
        backend = self.backend_payload()
        return {
            "deps": self.deps_payload(),
            "assets": bootstrap_assets.dl_status(),
            "backend": backend,
            "agg": self.aggregate_payload(backend=backend),
        }

    def enter(self) -> dict:
        """进入正式 WebUI：后端未启则启动，阻塞等待就绪（约 90 秒上限）。"""
        self._reset_if_dead()
        self.ensure_backend()
        if self.port is None:
            return {"ok": False, "error": self.backend_error or "无可用后端端口"}
        if self.owned and self.proc is not None and self.proc.poll() is not None:
            return {"ok": False, "error": "后端进程已退出（见 backend.log）", "port": self.port}
        ok, msg = self.wait_backend(self.port, deadline=90)
        if not ok:
            return {"ok": False, "error": msg, "port": self.port}
        # 浏览器首次 GET 带 ?t=<token>，后端据此种 cookie；之后的写操作才算授权。
        # 复用来的后端（api_token 为空或非本进程拉起）不追加参数，行为与以前一致。
        base = f"http://127.0.0.1:{self.port}/"
        if self.api_token and self.owned:
            base += "?" + urllib.parse.urlencode({"t": self.api_token})
        self.url = base
        return {"ok": True, "url": self.url, "port": self.port}


def _fallback_page(rt: BootstrapRuntime) -> HTMLResponse:
    """dist 缺失时的兜底页：提示 + status JSON，状态收集自身故障也兜住，绝不 500。"""
    try:
        payload = json.dumps(rt.status_payload(), ensure_ascii=False, indent=2)
    except Exception as exc:  # noqa: BLE001
        payload = json.dumps({"error": f"status 生成失败：{exc}"}, ensure_ascii=False)
    return HTMLResponse(_FALLBACK_HTML.replace("__STATUS__", html.escape(payload)))


def create_app(cfg: ShellConfig, log_hook=None, dist_dir: Path | None = None) -> FastAPI:
    """构建 bootstrap 迷你后端（瘦壳 shell.py 的唯一入口）。"""
    rt = BootstrapRuntime(cfg, log_hook)
    bootstrap_assets.configure(cfg, log_hook)
    app = FastAPI(title="XiangHua Bootstrap", docs_url=None, redoc_url=None)
    router = APIRouter(prefix="/api/bootstrap")

    @router.get("/status")
    def status():
        return rt.status_payload()

    @router.post("/deps/install")
    def deps_install():
        # 探测尚未出结果：等预热线程（find_spec）结束再装，避免盲装
        if rt.deps_snapshot["missing"] is None:
            return {"ok": False, "error": "依赖检测进行中，请稍后重试"}
        with rt.deps_lock:
            already = rt.deps["stage"] == "running"
        if not already:  # 安装中重复点击：幂等返回，不重复起线程
            rt.bootstrap_deps_async()
        return {"ok": True}

    @router.post("/assets/{key}/download")
    def asset_download(key: str):
        if key not in bootstrap_assets.asset_rows():
            return {"ok": False, "error": f"未知资产：{key}"}
        bootstrap_assets.dl_start(key)
        return {"ok": True}

    @router.post("/assets/download_all")
    def assets_download_all():
        """一键全部下载：把所有「待下载/上次失败」的资产并发开跑（各资产独立线程）。

        已就绪/下载中的行不动。**上次失败的即使 present 也要重下**——引擎旧判据
        会把半截下载算成就绪，那种行必须能被「全部下载」捞回来。
        返回逐项的触发结果。
        """
        started, skipped = [], []
        statuses = {row["key"]: row for row in bootstrap_assets.dl_status()}
        for key, _spec in bootstrap_assets.asset_rows().items():
            status = statuses.get(key)
            if status is None:      # 状态里没有这一行：不猜，跳过
                skipped.append(key)
                continue
            failed = status["stage"] == "done" and status["ok"] is False
            if status["stage"] == "running":
                skipped.append(key)
                continue
            if failed:
                bootstrap_assets.dl_start(key)
                started.append(key)
                continue
            if status["present"]:
                skipped.append(key)
                continue
            bootstrap_assets.dl_start(key)
            started.append(key)
        return {"ok": True, "started": started, "skipped": skipped}

    @router.post("/backend/retry")
    def backend_retry():
        """人工重试拉起后端（后端反复起不来时页面上的唯一动作）。"""
        return {"ok": True, **rt.retry_backend()}

    @router.post("/enter")
    def enter():
        return rt.enter()

    app.include_router(router)
    app.state.bootstrap = rt  # 瘦壳/测试取运行状态的窗口
    app.state.shutdown = rt.shutdown  # 瘦壳退出清理入口（幂等）
    rt.deps_probe_async()     # 后台预热依赖检测（find_spec，不 import torch）

    # -- 静态：dist 存在且含 bootstrap.html 时服务整个目录，"/" 固定指引导页 --
    if dist_dir is not None and (dist_dir / "bootstrap.html").is_file():
        @app.get("/", include_in_schema=False)
        def bootstrap_page():
            # 先于 mount 注册：/ 恒指 bootstrap.html，而非 StaticFiles 的 index.html
            return FileResponse(dist_dir / "bootstrap.html")

        app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="bootstrap-static")
    else:
        def fallback_page():
            return _fallback_page(rt)

        app.get("/", include_in_schema=False)(fallback_page)
        app.get("/bootstrap.html", include_in_schema=False)(fallback_page)
    return app
