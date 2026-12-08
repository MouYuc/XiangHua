"""像话 XiangHua · 桌面封装预览版启动壳（P1 路线的 30 分钟 spike）。

体验流程 = 评估文档 §10 的运行时行为设计的可运行示意：
  双击入口 → 单实例互斥 → 壳分配端口 → 以子进程拉起真实后端（uvicorn）
  → pywebview 壳窗口跑首启体检（复用 GET /api/environment 的真实 doctor 行）
  → 本地资产分档盘点（真实文件检查）→ 「模拟」资产下载向导（不写盘）
  → 进入已验收的 WebUI（frontend/dist，同源加载）→ 关窗即退、后端随壳结束。

预览版明确边界（README.md 里有完整说明）：
  * 体检/后端/资产盘点全部真实；资产下载是演示动画，不写盘不联网；
  * 路径仍是仓库布局（A1 的 XIANGHUA_HOME 参数化尚未实装）；
  * 壳依赖 pywebview（venv 内 --no-deps 安装）+ _vendor/proxy_tools 本地桩。

用法：`desktop/preview/像话预览版.bat`，或
  .venv\\Scripts\\python.exe desktop/preview/launcher.py
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

PREVIEW_DIR = Path(__file__).resolve().parent
REPO_ROOT = PREVIEW_DIR.parents[1]
VENDOR_DIR = PREVIEW_DIR / "_vendor"
BACKEND_LOG = PREVIEW_DIR / "backend.log"

sys.path.insert(0, str(VENDOR_DIR))  # proxy_tools 本地桩（BSD，见模块注释）

import webview  # noqa: E402  （venv 内 --no-deps 安装的 pywebview）


# ---------------------------------------------------------------- 常量

MUTEX_PORT = 7869          # 预览版单实例互斥占位端口（与业务端口分离）
PORT_CANDIDATES = range(7860, 7869)
HEALTH_TIMEOUT = 90        # 后端起不来的最久等待
ASSET_CACHE: dict[str, tuple[bool, str]] = {}
ASSET_LOCK = threading.Lock()


def _fmt_gb(n: int) -> str:
    return f"{n / (1024 ** 3):.2f} GB"


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path, onerror=lambda _e: None):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return total


# ---------------------------------------------------------------- 单实例

def acquire_single_instance() -> socket.socket | None:
    """预览版互斥：占住固定回环端口即持有实例权。"""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", MUTEX_PORT))
        sock.listen(1)
        return sock
    except OSError:
        return None


# ---------------------------------------------------------------- 后端

def _probe_backend(port: int, timeout: float = 2.5) -> bool:
    """该端口是否已在跑像话后端（复用判据：/api/overview 返回 JSON）。"""
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/overview", timeout=timeout
        ) as resp:
            json.loads(resp.read().decode("utf-8"))
            return True
    except Exception:  # noqa: BLE001
        return False


def pick_port() -> tuple[int, bool] | None:
    """返回 (端口, 复用现有后端?)；7860 上的像话后端会被复用而非再起一份。"""
    if _probe_backend(7860):
        return 7860, True
    for port in PORT_CANDIDATES:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port, False
            except OSError:
                continue
    return None


def start_backend(port: int) -> subprocess.Popen:
    cmd = [
        sys.executable, "-m", "uvicorn", "backend.app:app",
        "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
    ]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    log = open(BACKEND_LOG, "ab")
    return subprocess.Popen(
        cmd, cwd=str(REPO_ROOT), env=env, stdout=log, stderr=log,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def wait_backend(port: int, deadline: float = HEALTH_TIMEOUT) -> tuple[bool, str]:
    url = f"http://127.0.0.1:{port}/api/overview"
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                if resp.status == 200:
                    return True, "后端就绪（/api/overview 200）"
        except Exception as exc:  # noqa: BLE001
            if time.monotonic() > end - 2:
                return False, f"后端未就绪：{exc}"
        time.sleep(0.6)
    return False, "后端启动超时（见 backend.log）"


# ---------------------------------------------------------------- 体检

def _check_entry(name: str, ok: bool, detail: str) -> dict[str, str]:
    return {"name": name, "status": "ok" if ok else "bad", "detail": detail}


def check_local_assets() -> list[dict[str, str]]:
    """真实文件检查：必需/可选资产分档（评估文档 §1.2 的桌面版映射）。"""
    with ASSET_LOCK:
        if ASSET_CACHE:
            rows = [dict(name=n, present=p, detail=d) for n, (p, d) in ASSET_CACHE.items()]
            return rows

    def reg(name: str, *paths: Path, required: bool = True) -> None:
        ok, total = True, 0
        for p in paths:
            if p.is_file():
                total += p.stat().st_size
            elif p.is_dir():
                total += _dir_size(p)
            else:
                ok = False
        ASSET_CACHE[name] = (ok and total > 0, _fmt_gb(total) + ("" if ok else " · 缺失"))

    sovits = REPO_ROOT / "GPT-SoVITS"
    models = REPO_ROOT / ".guangpu_webui" / "models" / "models"
    reg("底模包 v2Pro（必需）",
        sovits / "GPT_SoVITS" / "pretrained_models" / "s1v3.ckpt",
        sovits / "GPT_SoVITS" / "pretrained_models" / "v2Pro" / "s2Gv2Pro.pth")
    reg("Whisper large-v3（必需）",
        models / "Systran--faster-whisper-large-v3")
    reg("SenseVoiceSmall（必需）",
        models / "iic--SenseVoiceSmall")
    reg("训练工具链（可选）", sovits / "tools", required=False)
    wavlm = list((REPO_ROOT / "third_party" / "knn-vc").glob("*.pt"))
    reg("kNN-VC / WavLM（可选）", REPO_ROOT / "third_party" / "knn-vc", *wavlm,
        required=False)
    reg("用户权重（用户数据）",
        sovits / "GPT_weights_v2Pro", sovits / "SoVITS_weights_v2Pro")

    with ASSET_LOCK:
        return [dict(name=n, present=p, detail=d) for n, (p, d) in ASSET_CACHE.items()]


def check_environment(port: int) -> list[dict[str, str]]:
    """真实 doctor 体检行：GET /api/environment（backend/api/routers/system.py）。"""
    rows: list[dict[str, str]] = []
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/environment", timeout=30
        ) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for row in data.get("rows", []):
            rows.append(_check_entry(str(row.get("name", "?")),
                                     row.get("status") == "ok",
                                     str(row.get("message", ""))))
    except Exception as exc:  # noqa: BLE001
        rows.append(_check_entry("doctor 体检", False, f"请求失败：{exc}"))
    return rows


# ---------------------------------------------------------------- 壳 API

def _shell_log(msg: str) -> None:
    """壳侧轻量日志（backend.log 是后端的；这个是壳/桥接的排障面）。"""
    try:
        with open(PREVIEW_DIR / "shell.log", "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except OSError:
        pass


class PreviewApi:
    """pywebview js_api：向导页通过 window.pywebview.api.* 调用。"""

    def __init__(self, port: int, owned_backend: bool = True) -> None:
        self.port = port
        self.owned_backend = owned_backend
        self.backend_ready = False
        _shell_log(f"js_api 初始化，端口 {port}，持有后端={owned_backend}")

    def status(self) -> dict:
        """向导页轮询的总状态：体检行 + 资产分档 + 端口。"""
        if not self.backend_ready:
            ok, msg = wait_backend(self.port, deadline=2)
            self.backend_ready = ok
        env_rows = check_environment(self.port) if self.backend_ready else []
        ffmpeg = shutil.which("ffmpeg")
        base_rows = [
            _check_entry("后端服务（uvicorn 子进程）", self.backend_ready,
                         f"127.0.0.1:{self.port}" if self.backend_ready
                         else "等待后端就绪…"),
            _check_entry("ffmpeg（随包优先，当前 PATH）", ffmpeg is not None,
                         Path(ffmpeg).name if ffmpeg else "未找到（wav 输出可用，MP3/媒体入库降级）"),
        ]
        readiness: dict = {}
        if self.backend_ready:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/api/synthesis/readiness", timeout=10
                ) as resp:
                    readiness = json.loads(resp.read().decode("utf-8"))
            except Exception:  # noqa: BLE001  预览版不阻塞于该可选面
                readiness = {}
        return {
            "port": self.port,
            "backend_ready": self.backend_ready,
            "checks": base_rows + env_rows,
            "assets": check_local_assets(),
            "readiness": readiness,
            "simulate_only": True,   # 预览版：下载向导固定为模拟演示
        }

    def bridge_ok(self) -> dict:
        """桥接自检：向导页在 pywebviewready 后调用，验证 JS↔Python 双向通路。"""
        _shell_log("bridge_ok 被调用 —— JS 桥接已建立")
        return {"ok": True}


# ---------------------------------------------------------------- 向导页

HTML = r"""<!doctype html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>像话 XiangHua · 预览版</title>
<style>
  :root { --bg:#FAF9F6; --ink:#191817; --mut:#6E6A64; --line:#E3E0D9;
          --ok:#69DDA4; --warn:#E8B44C; --bad:#D66; }
  * { box-sizing:border-box; margin:0; }
  body { background:var(--bg); color:var(--ink);
         font:14px/1.6 "Segoe UI", system-ui, sans-serif; padding:28px 32px; }
  .lbl { font:11px/1 "Cascadia Mono", Consolas, monospace; letter-spacing:.08em;
         text-transform:uppercase; color:var(--mut); }
  h1 { font-size:19px; font-weight:600; margin:6px 0 2px; }
  .sub { color:var(--mut); font-size:12px; margin-bottom:20px; }
  .row { display:flex; align-items:baseline; gap:10px; padding:9px 0;
         border-top:1px solid var(--line); }
  .row .name { min-width:250px; }
  .dot { width:8px; height:8px; border-radius:50%; background:var(--mut);
         flex:none; transform:translateY(-1px); }
  .ok .dot { background:var(--ok); } .bad .dot { background:var(--bad); }
  .warn .dot { background:var(--warn); }
  .detail { color:var(--mut); font-size:12px; }
  .badge { font:11px Consolas, monospace; padding:1px 7px; border:1px solid var(--line); }
  h2 { font-size:12px; margin:22px 0 4px; letter-spacing:.06em; }
  .bars { margin-top:6px; }
  .bar { margin:8px 0; }
  .bar .t { display:flex; justify-content:space-between; font-size:12px; }
  .bar .track { height:10px; background:#EFEBE3; border:1px solid var(--line); }
  .bar .fill { height:100%; width:0%; background:var(--ink); transition:width .2s; }
  .actions { margin-top:24px; display:flex; gap:10px; }
  button { font:13px/1 "Segoe UI", sans-serif; padding:10px 18px; cursor:pointer;
           border:2px solid var(--ink); background:transparent; color:var(--ink); }
  button.primary { background:var(--ink); color:var(--bg); }
  button:disabled { opacity:.35; cursor:default; }
  .note { margin-top:14px; font-size:11px; color:var(--mut); }
</style>
</head>
<body>
  <div class="lbl">XIANGHUA DESKTOP · PREVIEW</div>
  <h1>像话 XiangHua — 首启体检</h1>
  <div class="sub">预览版：体检与后端为真实运行，资产下载为模拟演示（不写盘不联网）。</div>
  <div id="boot" style="font-size:12px; color:#D66; min-height:18px;">正在连接壳…</div>

  <h2 class="lbl">① 环境体检（真实）</h2>
  <div id="checks"></div>

  <h2 class="lbl">② 本地资产分档（真实盘点）</h2>
  <div id="assets"></div>

  <h2 class="lbl">③ 资产下载向导（模拟）</h2>
  <div class="bars" id="bars"></div>

  <div class="actions">
    <button id="sim" onclick="simulate()">演示下载流程</button>
    <button id="enter" class="primary" onclick="enter()">进入像话</button>
  </div>
  <div class="note">进入后即已验收的 WebUI（合成 / 声音库 / 记录）。关窗即退出并结束后端。</div>

<script>
const BARS = [
  { name: "底模包 v2Pro", gb: 5.24 },
  { name: "Whisper large-v3", gb: 2.88 },
  { name: "SenseVoiceSmall", gb: 0.87 },
];
let api = null;          // window.pywebview.api（桥注入后才有，boot() 轮询等待）
let simDone = true;      // 资产已就绪的机器上默认允许直接进入
let booted = false;

function renderChecks(rows) {
  document.getElementById("checks").innerHTML = rows.map(c =>
    `<div class="${c.status === "ok" ? "row ok" : "row bad"}"><span class="dot"></span>` +
    `<span class="name">${c.name}</span>` +
    `<span class="badge ${c.status}">${c.status}</span>` +
    `<span class="detail">${c.detail}</span></div>`).join("");
}
function renderAssets(assets) {
  document.getElementById("assets").innerHTML = assets.map(a =>
    `<div class="row ${a.present ? "ok" : "bad"}"><span class="dot"></span>` +
    `<span class="name">${a.name}</span>` +
    `<span class="badge">${a.present ? "在位" : "缺失"}</span>` +
    `<span class="detail">${a.detail}</span></div>`).join("");
}
function renderBars() {
  document.getElementById("bars").innerHTML = BARS.map((b, i) =>
    `<div class="bar"><div class="t"><span>${b.name}</span>` +
    `<span id="pct${i}">0%</span></div>` +
    `<div class="track"><div class="fill" id="fill${i}"></div></div></div>`).join("");
}
function setBoot(msg) {
  document.getElementById("boot").textContent = msg;
}
function refresh() {
  if (!api) return;
  api.status().then(s => {
    setBoot("");
    renderChecks(s.checks);
    renderAssets(s.assets);
    document.getElementById("enter").disabled = !(simDone && s.backend_ready);
    if (!s.backend_ready) setTimeout(refresh, 1500);
  }).catch(e => setBoot("体检调用失败：" + e));
}
function boot() {
  if (booted) return;
  if (!(window.pywebview && window.pywebview.api)) {
    setTimeout(boot, 150);
    return;
  }
  booted = true;
  api = window.pywebview.api;
  api.bridge_ok && api.bridge_ok();
  refresh();
}
function simulate() {
  if (document.getElementById("sim").disabled) return;
  document.getElementById("sim").disabled = true;
  simDone = false;
  renderBars();
  let t = 0;
  const tick = setInterval(() => {
    t += 1;
    BARS.forEach((b, i) => {
      const done = t >= (i + 1) * 10;
      const pct = Math.min(100, Math.round(t * 100 / 30 + (i ? -i * 10 : 0)));
      const shown = done ? 100 : Math.max(0, pct);
      document.getElementById(`fill${i}`).style.width = shown + "%";
      document.getElementById(`pct${i}`).textContent =
        shown + "% · " + (shown / 100 * b.gb).toFixed(2) + " GB";
    });
    if (t >= 32) {
      clearInterval(tick);
      simDone = true;
      document.getElementById("sim").textContent = "演示完成（未写盘）";
      if (booted) document.getElementById("enter").disabled = false;
    }
  }, 180);
}
function enter() {
  if (!api) { setBoot("壳桥接未就绪，请重开预览版。"); return; }
  api.status().then(s => { location.href = `http://127.0.0.1:${s.port}/`; })
              .catch(e => setBoot("进入失败：" + e));
}
renderBars();
window.addEventListener("pywebviewready", boot);
setTimeout(boot, 300);   // 双保险：错过事件也能轮询到桥
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- 主流程

def main() -> int:
    try:  # 每次启动截断壳日志，方便当轮排障
        open(PREVIEW_DIR / "shell.log", "w", encoding="utf-8").close()
    except OSError:
        pass
    mutex = acquire_single_instance()
    if mutex is None:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, "像话预览版已在运行（可将已有窗口切到前台）。",
                "像话 XiangHua · 预览版", 0x40)
        except Exception:  # noqa: BLE001
            print("像话预览版已在运行。")
        return 0

    picked = pick_port()
    if picked is None:
        print("7860-7868 全部被占用，无法启动预览版。")
        return 1
    port, reuse = picked
    print(f"[preview] 后端端口 {port}（{'复用已在运行的像话后端' if reuse else '新起 uvicorn'}），日志 {BACKEND_LOG}")

    proc = None if reuse else start_backend(port)
    try:
        api = PreviewApi(port, owned_backend=not reuse)
        webview.create_window(
            "像话 XiangHua · 预览版", html=HTML,
            js_api=api, width=1320, height=860, min_size=(1024, 700),
        )
        webview.start()
    except Exception as exc:  # noqa: BLE001  壳失败 → 浏览器兜底
        print(f"[preview] 桌面壳不可用（{exc}），退化为浏览器模式。")
        import webbrowser
        webbrowser.open(f"http://127.0.0.1:{port}/")
        try:
            while proc is not None and proc.poll() is None:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        print("[preview] 已退出，后端进程结束。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
