"""bootstrap_app 契约回归（方案 §4 步骤 3）。

与 test_bootstrap_assets 同址理由：pyproject testpaths 只收 backend/tests，
本目录不进后端测试基线计数，用 `pytest desktop/shell/tests` 单独跑。

纪律：重活全 stub——deps 探测（torch import）、后端 spawn（绝不真起进程）、
活后端探测（网络）；TestClient 只打契约面。"""

import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

SHELL_DIR = Path(__file__).resolve().parents[1]
if str(SHELL_DIR) not in sys.path:
    sys.path.insert(0, str(SHELL_DIR))

import bootstrap_app  # noqa: E402
import bootstrap_assets  # noqa: E402
import bootstrap_config  # noqa: E402


class FakeProc:
    """stub 后端子进程：poll() 恒 None = 活着。"""

    def poll(self):
        return None


def make_cfg(app_dir, home=None, engine_repo=""):
    lines = []
    if home is not None:
        lines.append(f"home={home}")
    if engine_repo:
        lines.append(f"engine_repo={engine_repo}")
    (app_dir.parent / "xianghua.conf").write_text("\n".join(lines), encoding="utf-8")
    return bootstrap_config.resolve(app_dir, fallback_python=app_dir.parent / "runtime" / "python.exe")


@pytest.fixture()
def stubs(tmp_path, monkeypatch):
    """公共护栏：探测/活后端探测/资产下载/Popen 全 stub，绝不真起进程。"""
    monkeypatch.setattr(bootstrap_app, "_probe_modules", lambda: ["torch"])
    # 预热线程改 no-op：快照由测试手动设定，消除竞态
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "deps_probe_async", lambda self: None)
    state = {"start": [], "popen": [], "dl": []}

    def fake_probe(self, port, timeout=2.5):
        return False

    def fake_popen(cmd, **kwargs):
        # Popen 层总闸：依赖安装与后端 spawn 的任何真实进程都到此为止
        state["start"].append(cmd)
        state["popen"].append({"cmd": cmd, **kwargs})
        return FakeProc()

    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "probe_backend", fake_probe)
    monkeypatch.setattr(bootstrap_app.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(bootstrap_assets, "dl_start", lambda key: state["dl"].append(key))
    state["app_dir"] = tmp_path / "app"
    state["app_dir"].mkdir()
    return state


def make_app(stubs, **kw):
    cfg = make_cfg(stubs["app_dir"])
    return bootstrap_app.create_app(cfg, log_hook=lambda _m: None, **kw)


def set_missing(rt, missing):
    """手动落依赖快照（等价预热线程出结果，确定性）。"""
    rt.deps_snapshot["missing"] = list(missing)


# ---------------------------------------------------------------- status 契约

def test_status_contract_shape(stubs):
    app = make_app(stubs)
    set_missing(app.state.bootstrap, ["torch"])
    client = TestClient(app)
    resp = client.get("/api/bootstrap/status")
    assert resp.status_code == 200
    data = resp.json()
    assert set(data) == {"deps", "assets", "backend", "agg"}
    assert set(data["deps"]) == {"missing", "stage", "ok", "lines", "error", "pending"}
    assert data["deps"]["missing"] == ["torch"]
    assert data["deps"]["stage"] == "idle"
    assert data["deps"]["ok"] is None
    assert data["deps"]["pending"] is False
    assert data["deps"]["error"] == ""
    assert isinstance(data["deps"]["lines"], list)
    assert isinstance(data["assets"], list) and data["assets"]
    for row in data["assets"]:
        assert set(row) == {"key", "label", "present", "stage", "ok", "got", "total", "note", "error"}
    assert [row["key"] for row in data["assets"]] == ["ffmpeg", "whisper", "sensevoice"]
    assert set(data["backend"]) == {"ready", "port", "url", "error", "starting", "spawn_failures"}
    assert data["backend"]["ready"] is False and data["backend"]["port"] is None
    # 聚合（波形/极简列表共用真相）：deps 折叠为"运行环境"一项 + assets 三项
    agg = data["agg"]
    assert set(agg) == {"pct", "done_bytes", "total_bytes", "speed_mbps", "eta_min",
                        "enter_ready", "blockers", "free_bytes", "items"}
    assert agg["items"][0]["key"] == "deps"
    assert [it["key"] for it in agg["items"][1:]] == ["ffmpeg", "whisper", "sensevoice"]
    for it in agg["items"]:
        assert {"key", "label", "stage", "present", "ok"} <= set(it)
    assert agg["pct"] == 0.0 and agg["enter_ready"] is False
    assert agg["blockers"]        # 缺失项要在 blockers 里说清楚


def test_status_pending_while_probing(stubs):
    app = make_app(stubs)
    client = TestClient(app)
    data = client.get("/api/bootstrap/status").json()
    assert data["deps"]["pending"] is True
    assert data["deps"]["missing"] == []


def test_status_autostart_when_deps_ok(stubs, monkeypatch):
    # 依赖齐 → 旧 status() 的按需拉起语义：自动择端口拉后端
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "pick_port", lambda self: (7860, False))
    app = make_app(stubs)
    set_missing(app.state.bootstrap, [])
    client = TestClient(app)
    data = client.get("/api/bootstrap/status").json()
    assert len(stubs["start"]) == 1           # 恰好 spawn 一次，端口 7860
    cmd = stubs["start"][0]
    assert "--port" in cmd and cmd[cmd.index("--port") + 1] == "7860"
    assert data["backend"]["port"] == 7860
    assert data["backend"]["ready"] is False          # stub 探测恒 False
    assert data["backend"]["url"] is None
    client.get("/api/bootstrap/status")               # 第二次轮询：不重复拉起
    assert len(stubs["start"]) == 1


# ---------------------------------------------------------------- deps 探测与安装

def test_probe_modules_uses_find_spec_not_import(monkeypatch):
    """2026-11-30 审计：deps 探测必须是 find_spec（不执行模块代码）。

    此前用 ``__import__``：壳一启动就把 torch 拉进壳进程（内存 + 违反
    「引导期不做重活」纪律）。这里钉死「只问存在性、不 import」。"""
    seen = []

    def fake_find_spec(name):
        seen.append(name)
        return None if name == "torch" else object()

    monkeypatch.setattr(bootstrap_app.importlib.util, "find_spec", fake_find_spec)
    assert bootstrap_app._probe_modules() == ["torch"]
    assert seen == list(bootstrap_app.DEPS_MODULES)


def test_probe_modules_treats_spec_errors_as_missing(monkeypatch):
    def broken_find_spec(name):
        raise ValueError("bad spec")

    monkeypatch.setattr(bootstrap_app.importlib.util, "find_spec", broken_find_spec)
    assert bootstrap_app._probe_modules() == list(bootstrap_app.DEPS_MODULES)


def test_deps_missing_memoization_and_recompute(tmp_path, monkeypatch):
    calls = []

    def fake_probe():
        calls.append(1)
        return ["torch"]

    monkeypatch.setattr(bootstrap_app, "_probe_modules", fake_probe)
    rt = bootstrap_app.BootstrapRuntime(make_cfg(tmp_path / "app" if not (tmp_path / "app").exists() else tmp_path / "app"))
    assert rt.deps_missing() == ["torch"]
    assert rt.deps_missing() == ["torch"]     # 记忆化：不重复 import 探测
    assert len(calls) == 1
    with rt.deps_lock:
        rt.deps["stage"] = "done"
    assert rt.deps_missing() == ["torch"]     # done 后强制重算一次
    assert len(calls) == 2


def test_deps_install_triggers_background(stubs, monkeypatch):
    calls = []
    done = threading.Event()

    def fake_bootstrap_deps(self):
        calls.append(1)
        with self.deps_lock:
            self.deps["stage"] = "done"
            self.deps["ok"] = True
        done.set()

    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "bootstrap_deps", fake_bootstrap_deps)
    app = make_app(stubs)
    set_missing(app.state.bootstrap, ["torch"])
    client = TestClient(app)
    resp = client.post("/api/bootstrap/deps/install")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert done.wait(5)
    assert calls == [1]


def test_deps_install_while_probing_returns_hint(stubs, monkeypatch):
    calls = []
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "bootstrap_deps",
                        lambda self: calls.append(1))
    app = make_app(stubs)
    app.state.bootstrap.deps_snapshot["missing"] = None  # 强制回到「检测中」
    client = TestClient(app)
    resp = client.post("/api/bootstrap/deps/install")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert "检测" in body["error"]
    assert calls == []                        # 检测中不得盲装


def test_create_app_starts_probe_warmup(stubs, monkeypatch):
    calls = []
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "deps_probe_async",
                        lambda self: calls.append(1))
    make_app(stubs)
    assert calls == [1]                       # 首屏预热语义由 create_app 保证


# ---------------------------------------------------------------- 资产下载

def test_assets_unknown_key(stubs):
    app = make_app(stubs)
    client = TestClient(app)
    resp = client.post("/api/bootstrap/assets/nope/download")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert "nope" in body["error"]
    assert stubs["dl"] == []


def test_assets_known_key_calls_dl_start(stubs):
    app = make_app(stubs)
    client = TestClient(app)
    resp = client.post("/api/bootstrap/assets/ffmpeg/download")
    assert resp.json() == {"ok": True}
    assert stubs["dl"] == ["ffmpeg"]


def test_assets_download_all_starts_pending_only(stubs, monkeypatch):
    """一键全部下载：只对「未就绪且未在跑」的资产触发，跳过已就绪/下载中。"""
    monkeypatch.setattr(bootstrap_assets, "dl_status", lambda: [
        {"key": "ffmpeg", "label": "", "present": False, "stage": "idle", "ok": None,
         "got": 0, "total": 0, "note": "", "error": ""},
        {"key": "whisper", "label": "", "present": True, "stage": "idle", "ok": None,
         "got": 0, "total": 0, "note": "", "error": ""},
        {"key": "sensevoice", "label": "", "present": False, "stage": "running", "ok": None,
         "got": 0, "total": 0, "note": "", "error": ""},
    ])
    app = make_app(stubs)
    client = TestClient(app)
    resp = client.post("/api/bootstrap/assets/download_all")
    body = resp.json()
    assert body["ok"] is True
    assert body["started"] == ["ffmpeg"]            # 未就绪 → 触发
    assert body["skipped"] == ["whisper", "sensevoice"]  # 已就绪/下载中 → 跳过
    assert stubs["dl"] == ["ffmpeg"]


# ---------------------------------------------------------------- enter / 后端管理

def test_enter_reuses_live_backend_on_7860(stubs, monkeypatch):
    """token 未启用（api_token 为空）时保持旧行为：7860 有活后端就直接复用。"""
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "probe_backend",
                        lambda self, port, timeout=2.5: True)   # 7860 有活后端
    app = make_app(stubs)
    app.state.bootstrap.api_token = ""      # 显式关闭 token 模式（dev/浏览器形态）
    client = TestClient(app)
    resp = client.post("/api/bootstrap/enter")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"ok": True, "url": "http://127.0.0.1:7860/", "port": 7860}
    assert stubs["start"] == []               # 复用，不 spawn
    assert app.state.bootstrap.owned is False


def test_token_mode_never_reuses_foreign_backend(stubs, monkeypatch):
    """token 模式下不能复用别处拉起的后端：旧后端不认新 token，写操作会 403。

    7860 上的活后端按「上次会话的孤儿」处理：尽力结束并把端口接管下来自己拉起。
    """
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "probe_backend",
                        lambda self, port, timeout=2.5: True)
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "_kill_port_listener",
                        lambda self, port: True)
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "_bind_port",
                        lambda self, port, attempts=1: True)
    rt = bootstrap_app.BootstrapRuntime(make_cfg(stubs["app_dir"]))
    assert rt.api_token                       # 默认生成
    assert rt.pick_port() == (7860, False)    # 接管端口，但不是 reused


def test_kill_port_listener_only_accepts_own_backend(stubs):
    """7860 是 SD-WebUI 等常见默认端口：只认「本安装的 uvicorn backend.app」这一种监听者。

    否则 token 模式接管端口时会把用户别的 python 服务一起杀掉。
    """
    cfg = make_cfg(stubs["app_dir"])
    rt = bootstrap_app.BootstrapRuntime(cfg)

    class FakeProc:
        def __init__(self, cmdline, cwd):
            self._cmdline = cmdline
            self._cwd = cwd

        def cmdline(self):
            return self._cmdline

        def cwd(self):
            return self._cwd

    own = FakeProc(
        ["python.exe", "-m", "uvicorn", "backend.app:app", "--port", "7860"], str(cfg.workdir)
    )
    foreign_port = FakeProc(["python.exe", "launch.py", "--port", "7860"], "D:\\SD-WebUI")
    foreign_cmd = FakeProc(["python.exe", "server.py"], str(cfg.workdir))

    assert rt._is_own_backend(own) is True
    assert rt._is_own_backend(foreign_port) is False   # 别人的服务
    assert rt._is_own_backend(foreign_cmd) is False    # 同目录但不是本安装后端


def test_enter_spawns_backend_and_returns_url(stubs, monkeypatch):
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "pick_port", lambda self: (7860, False))
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "probe_backend",
                        lambda self, port, timeout=2.5: True)   # wait_backend 首轮即就绪
    app = make_app(stubs)
    client = TestClient(app)
    resp = client.post("/api/bootstrap/enter")
    body = resp.json()
    assert body["ok"] is True and body["port"] == 7860
    # 进入地址带引导期 token（浏览器首次 GET 拿 cookie），token 必须与子进程 env 一致
    token = app.state.bootstrap.api_token
    assert body["url"] == f"http://127.0.0.1:7860/?t={token}"
    assert len(stubs["start"]) == 1           # spawn 恰一次
    assert stubs["popen"][0]["env"]["XIANGHUA_API_TOKEN"] == token
    assert app.state.bootstrap.url == body["url"]


def test_enter_timeout_returns_error(stubs, monkeypatch):
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "pick_port", lambda self: (7860, False))
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "wait_backend",
                        lambda self, port, deadline=90: (False, "后端启动超时（见 backend.log）"))
    app = make_app(stubs)
    client = TestClient(app)
    body = client.post("/api/bootstrap/enter").json()
    assert body["ok"] is False
    assert "超时" in body["error"]
    assert body["port"] == 7860


def test_pick_port_reuse_or_free(stubs, monkeypatch):
    """pick_port 本体：活后端复用 / 择空端口（范围断言，不赌本机端口占用）。"""
    rt = bootstrap_app.BootstrapRuntime(make_cfg(stubs["app_dir"]))
    rt.api_token = ""                         # 复用语义只在 token 模式关闭时存在
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "probe_backend",
                        lambda self, port, timeout=2.5: True)
    assert rt.pick_port() == (7860, True)
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "probe_backend",
                        lambda self, port, timeout=2.5: False)
    picked = rt.pick_port()
    assert picked is None or (picked[1] is False and 7860 <= picked[0] <= 7868)


def test_backend_command_and_env(stubs):
    cfg = make_cfg(stubs["app_dir"])
    rt = bootstrap_app.BootstrapRuntime(cfg)
    assert rt.backend_command(7860) == [
        str(cfg.python_exe), "-m", "uvicorn", "backend.app:app",
        "--host", "127.0.0.1", "--port", "7860", "--log-level", "warning",
    ]
    assert rt.backend_env()["PYTHONIOENCODING"] == "utf-8"


def test_start_backend_popen_kwargs(stubs):
    """start_backend 本体：Popen 参数逐项核对（cmd/cwd/env/日志追加/无窗）。"""
    cfg = make_cfg(stubs["app_dir"])
    rt = bootstrap_app.BootstrapRuntime(cfg)
    proc = rt.start_backend(7860)
    assert isinstance(proc, FakeProc)
    captured = stubs["popen"][0]
    assert captured["cmd"] == rt.backend_command(7860)
    assert captured["cwd"] == str(cfg.workdir)
    assert captured["env"]["PYTHONIOENCODING"] == "utf-8"
    assert captured["creationflags"] == getattr(bootstrap_app.subprocess, "CREATE_NO_WINDOW", 0)
    assert Path(captured["stdout"].name).name == "backend.log"
    assert Path(captured["stderr"].name).name == "backend.log"
    assert captured["stdout"].mode == "ab"    # 追加语义


# ---------------------------------------------------------------- 静态与兜底页

def test_fallback_page_when_dist_missing(stubs):
    app = make_app(stubs, dist_dir=None)
    set_missing(app.state.bootstrap, ["torch"])
    client = TestClient(app)
    for path in ("/", "/bootstrap.html"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert "引导界面构建缺失" in resp.text
        assert "&quot;deps&quot;" in resp.text          # status JSON 内嵌（html 转义后）
        assert "&quot;missing&quot;" in resp.text
    # 完全不传 dist_dir 同样兜底
    resp = client.get("/")
    assert resp.status_code == 200


def test_dist_dir_served_when_bootstrap_html_present(stubs, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "bootstrap.html").write_text("<!doctype html><title>引导页 OK</title>", encoding="utf-8")
    (dist / "app.js").write_text("console.log('bootstrap');", encoding="utf-8")
    app = make_app(stubs, dist_dir=dist)
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "引导页 OK" in resp.text           # "/" 默认页 = bootstrap.html
    assert client.get("/app.js").status_code == 200
    assert client.get("/api/bootstrap/status").status_code == 200  # API 不被静态 mount 吞掉


# ---------------------------------------------------------------- spike 规范守卫 + wheelhouse

def test_spike_rules_source_guards():
    """spike S1 教训落成断言：不用 future annotations、不 import pywebview。
    行锚定正则：只拦真实 import 语句，不误伤文档字符串里的字面量。"""
    import re

    source = (SHELL_DIR / "bootstrap_app.py").read_text(encoding="utf-8")
    assert re.search(r"^from __future__", source, re.M) is None
    assert re.search(r"^\s*import\s+webview", source, re.M) is None

    # shell.py：同一 future-annotations 禁令（它合法 import webview，只查这一条）
    shell_source = (SHELL_DIR / "shell.py").read_text(encoding="utf-8")
    assert re.search(r"^from __future__", shell_source, re.M) is None


def test_wheelhouse_installed_after_requirements(stubs, monkeypatch):
    """B6：无 cp310-win wheel 的包由随包 wheelhouse 本地安装（requirements 之后）。
    顺带回归 spike 守卫：bootstrap_deps 收尾必须走 fresh 子进程验证（假阳性防线）。"""
    import io

    class FakeProc2:
        """带空 stdout 的假子进程：_stream_into 正常收尾，rc=0。"""

        def __init__(self):
            self.stdout = io.StringIO("")

        def wait(self):
            return 0

        def poll(self):
            return 0

    monkeypatch.setattr(bootstrap_app.subprocess, "Popen",
                        lambda cmd, **kw: stubs["start"].append(cmd) or FakeProc2())
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "deps_fresh_check",
                        lambda self: (True, ""))
    uv_exe = stubs["app_dir"].parent / "runtime" / "Scripts" / "uv.exe"
    uv_exe.parent.mkdir(parents=True, exist_ok=True)
    uv_exe.write_bytes(b"x")
    wh = stubs["app_dir"] / "wheelhouse"
    wh.mkdir()
    (wh / "eunjeon-0.4.0-cp310-cp310-win_amd64.whl").write_bytes(b"x")

    rt = bootstrap_app.BootstrapRuntime(make_cfg(stubs["app_dir"]))
    monkeypatch.setattr(bootstrap_app, "_probe_modules", lambda: [])
    rt.bootstrap_deps()

    joined = [" ".join(c) if isinstance(c, list) else str(c) for c in stubs["start"]]
    assert any("eunjeon-0.4.0" in j for j in joined), joined
    # 顺序：requirements 之后、fresh 验证之前（wheelhouse 内容要进 fresh 验证范围）
    reqs_idx = max(i for i, j in enumerate(joined) if "requirements.txt" in j)
    whl_idx = min(i for i, j in enumerate(joined) if "eunjeon-0.4.0" in j)
    assert whl_idx > reqs_idx
    assert rt.deps["ok"] is True and rt.deps["stage"] == "done"


def test_wheelhouse_absent_is_noop(stubs, monkeypatch):
    import io

    class FakeProc2:
        def __init__(self):
            self.stdout = io.StringIO("")

        def wait(self):
            return 0

        def poll(self):
            return 0

    monkeypatch.setattr(bootstrap_app.subprocess, "Popen",
                        lambda cmd, **kw: stubs["start"].append(cmd) or FakeProc2())
    monkeypatch.setattr(bootstrap_app, "_probe_modules", lambda: [])
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "deps_fresh_check",
                        lambda self: (True, ""))
    uv_exe = stubs["app_dir"].parent / "runtime" / "Scripts" / "uv.exe"
    uv_exe.parent.mkdir(parents=True, exist_ok=True)
    uv_exe.write_bytes(b"x")
    rt = bootstrap_app.BootstrapRuntime(make_cfg(stubs["app_dir"]))
    rt.deps_snapshot["missing"] = ["torch"]
    rt.bootstrap_deps()
    joined = [" ".join(c) if isinstance(c, list) else str(c) for c in stubs["start"]]
    assert not any("eunjeon-0.4.0" in j for j in joined)
    assert rt.deps["ok"] is True


# ---------------------------------------------------------------- 进入闸门诚实化（P1）

def _asset_row(key, present=False, stage="idle", ok=None, label=None, error=""):
    return {"key": key, "label": label or key, "present": present, "stage": stage,
            "ok": ok, "got": 0, "total": 0, "note": "", "error": error}


def _patch_rows(monkeypatch, rows):
    monkeypatch.setattr(bootstrap_assets, "dl_status", lambda: [dict(r) for r in rows])


def _ready_status(stubs, monkeypatch, rows):
    """环境齐 + 后端活的引导页状态（供闸门断言用）。"""
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "pick_port", lambda self: (7860, False))
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "probe_backend",
                        lambda self, port, timeout=2.5: True)
    _patch_rows(monkeypatch, rows)
    app = make_app(stubs)
    set_missing(app.state.bootstrap, [])
    return app


def test_enter_ready_false_when_engine_row_missing(stubs, monkeypatch):
    """engine_repo 为空 → 引擎项整行不出现，不能因为"没得检查"就放行。"""
    app = _ready_status(stubs, monkeypatch, [
        _asset_row("ffmpeg", present=True, stage="done", ok=True),
        _asset_row("whisper", present=True, stage="done", ok=True),
        _asset_row("sensevoice", present=True, stage="done", ok=True),
    ])
    data = TestClient(app).get("/api/bootstrap/status").json()
    assert data["agg"]["enter_ready"] is False
    assert data["agg"]["pct"] <= 99.0                    # 缺必需项不得报 100%
    assert any("engine_repo" in b for b in data["agg"]["blockers"])


def test_enter_ready_false_when_engine_present_false(stubs, monkeypatch):
    monkeypatch.setattr(bootstrap_app.bootstrap_assets, "asset_rows", lambda: {
        "engine": {"label": "引擎 GPT-SoVITS", "kind": "modelscope"},
    })
    app = _ready_status(stubs, monkeypatch, [
        _asset_row("engine", present=False, stage="done", ok=False,
                   label="引擎 GPT-SoVITS", error="HTTP 404"),
        _asset_row("sensevoice", present=True, stage="done", ok=True),
    ])
    data = TestClient(app).get("/api/bootstrap/status").json()
    assert data["agg"]["enter_ready"] is False
    assert data["agg"]["pct"] <= 99.0
    assert any("引擎" in b and "失败" in b for b in data["agg"]["blockers"])
    # 失败的引擎即使 present 也要能被「全部下载」捞回来
    started: list[str] = []
    monkeypatch.setattr(bootstrap_assets, "dl_start", lambda key: started.append(key))
    body = TestClient(app).post("/api/bootstrap/assets/download_all").json()
    assert "engine" in body["started"] and started == ["engine"]


def test_enter_ready_true_when_required_complete(stubs, monkeypatch):
    app = _ready_status(stubs, monkeypatch, [
        _asset_row("engine", present=True, stage="done", ok=True, label="引擎"),
        _asset_row("sensevoice", present=True, stage="done", ok=True, label="读回"),
    ])
    data = TestClient(app).get("/api/bootstrap/status").json()
    assert data["agg"]["enter_ready"] is True
    assert data["agg"]["blockers"] == []
    assert data["agg"]["pct"] == 100.0 or data["agg"]["pct"] > 99.0


# ---------------------------------------------------------------- 后端可诊断（P1）

def test_backend_error_exposed_and_retry_endpoint(stubs, monkeypatch):
    """后端起不来时页面必须能解释：status.backend.error + 人工重试入口。"""
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "pick_port", lambda self: None)
    app = make_app(stubs)
    set_missing(app.state.bootstrap, [])
    client = TestClient(app)

    data = client.get("/api/bootstrap/status").json()
    assert data["backend"]["ready"] is False
    assert data["backend"]["error"]                       # 以前这里只有 ready/port/url
    assert any("后端" in b for b in data["agg"]["blockers"])

    # 人工重试：放通端口后必须真能拉起
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "pick_port", lambda self: (7860, False))
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "probe_backend",
                        lambda self, port, timeout=2.5: True)
    body = client.post("/api/bootstrap/backend/retry").json()
    assert body["ok"] is True and body["port"] == 7860 and body["ready"] is True
    assert body["error"] == ""


def test_fresh_check_after_three_spawn_failures(stubs, monkeypatch):
    """find_spec 全在 ≠ 能 import：后端连崩 3 次后用全新子进程复核并外露结论。"""
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "deps_fresh_check",
                        lambda self: (False, "ModuleNotFoundError: torch"))
    rt = bootstrap_app.BootstrapRuntime(make_cfg(stubs["app_dir"]))
    rt.port = 7860
    rt.owned = True

    class DeadProc:
        def poll(self):
            return -1

    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "pick_port", lambda self: (7860, False))
    rt.proc = DeadProc()
    for _ in range(3):
        rt._reset_if_dead()
        rt.proc = DeadProc()
        rt.port = rt.port or 7860

    for _ in range(100):                                  # 等后台复核线程落状态
        if rt.deps["ok"] is False:
            break
        import time as _t
        _t.sleep(0.02)
    assert rt.deps["ok"] is False
    assert "包体" in rt.deps["error"]
    payload = rt.deps_payload()
    assert payload["ok"] is False and "包体" in payload["error"]


def test_reuse_backend_dead_resets_port(stubs, monkeypatch):
    """复用来的后端失联（非本进程拉起）→ 探测连续失败后复位，走正常拉起。"""
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "probe_backend",
                        lambda self, port, timeout=2.5: False)
    rt = bootstrap_app.BootstrapRuntime(make_cfg(stubs["app_dir"]))
    rt.port = 7860
    rt.owned = False
    for _ in range(bootstrap_app.BootstrapRuntime.PROBE_FAILURES_BEFORE_RESET):
        rt.backend_payload()
    assert rt.port is None and rt.proc is None


# ---------------------------------------------------------------- 只增不减 / 断点续传（P2）

def test_speed_cleared_when_no_progress(stubs, monkeypatch):
    """5 秒没有新字节就把速度清零，别让界面挂着假速度/假 ETA。"""
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "probe_backend",
                        lambda self, port, timeout=2.5: False)
    _patch_rows(monkeypatch, [_asset_row("engine", present=False)])
    rt = bootstrap_app.BootstrapRuntime(make_cfg(stubs["app_dir"]))
    rt.deps_snapshot["missing"] = []
    with rt.deps_lock:
        rt.deps["stage"] = "done"
        rt.deps["ok"] = True
    first = rt.aggregate_payload()
    import time as _t
    now = _t.monotonic()
    with rt._agg_lock:
        rt._agg_prev = (now - 10, float(first["done_bytes"]))
        rt._agg_updated = now - 10
        rt._speed_mbps = 1.5
    second = rt.aggregate_payload()
    assert second["speed_mbps"] is None
    assert second["eta_min"] is None


def test_auto_resume_partial_assets_once(stubs, monkeypatch):
    started = []
    monkeypatch.setattr(bootstrap_app.bootstrap_assets, "resume_candidates",
                        lambda: ["whisper"])
    monkeypatch.setattr(bootstrap_app.bootstrap_assets, "dl_start",
                        lambda key: started.append(key))
    monkeypatch.setattr(bootstrap_app.BootstrapRuntime, "probe_backend",
                        lambda self, port, timeout=2.5: False)
    app = make_app(stubs)
    set_missing(app.state.bootstrap, [])
    client = TestClient(app)
    client.get("/api/bootstrap/status")
    client.get("/api/bootstrap/status")
    assert started == ["whisper"]      # 每会话每资产只自动续传一次


