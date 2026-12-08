"""bootstrap_config / bootstrap_assets 平移回归（方案 §4 步骤 2）。

刻意放在 desktop/shell/tests（不在 backend/tests）：
pyproject testpaths 只收 backend/tests，本文件不进入后端测试基线计数，
用 `pytest desktop/shell/tests` 单独跑。"""

import sys
from pathlib import Path

import pytest

SHELL_DIR = Path(__file__).resolve().parents[1]
if str(SHELL_DIR) not in sys.path:
    sys.path.insert(0, str(SHELL_DIR))

import bootstrap_assets  # noqa: E402
import bootstrap_config  # noqa: E402


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    monkeypatch.delenv("XIANGHUA_HOME", raising=False)
    monkeypatch.delenv("XIANGHUA_ENGINE_REPO", raising=False)
    bootstrap_assets._DL_STATE.clear()
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    return app_dir


def make_cfg(app_dir, home=None, engine_repo=""):
    lines = []
    if home is not None:
        lines.append(f"home={home}")
    if engine_repo:
        lines.append(f"engine_repo={engine_repo}")
    (app_dir.parent / "xianghua.conf").write_text("\n".join(lines), encoding="utf-8")
    return bootstrap_config.resolve(app_dir, fallback_python=app_dir.parent / "runtime" / "python.exe")


# ---------------------------------------------------------------- 配置解析

def test_conf_comments_and_relative_paths(fresh):
    conf = fresh.parent / "xianghua.conf"
    conf.write_text(
        "# 注释行\n; 分号注释\n\npython=runtimes\\pythonw.exe\nworkdir=code\n",
        encoding="utf-8",
    )
    cfg = bootstrap_config.resolve(fresh)
    assert cfg.python_exe == (fresh.parent / "runtimes" / "pythonw.exe").resolve()
    assert cfg.workdir == (fresh.parent / "code").resolve()
    assert cfg.engine_repo == ""


def test_resolve_defaults_no_conf(fresh):
    cfg = bootstrap_config.resolve(fresh, fallback_python=fresh / "runtime" / "python.exe")
    assert cfg.workdir == fresh
    assert cfg.data_home == fresh                      # 仓库布局回落
    assert cfg.bin_dir == fresh.parent / "bin"
    assert cfg.python_exe == fresh / "runtime" / "python.exe"


def test_home_empty_keeps_repo_layout(fresh, monkeypatch):
    monkeypatch.setenv("XIANGHUA_HOME", r"D:\somewhere")
    cfg = make_cfg(fresh, home="")                     # home= 空值 = 显式清空 → env 兜底
    assert cfg.data_home == Path(r"D:\somewhere")
    cfg2 = make_cfg(fresh, home="")
    assert cfg2.data_home == Path(r"D:\somewhere")     # 语义与旧 _load_conf 的 or 链一致


def test_engine_repo_conf_overrides_env(fresh, monkeypatch):
    monkeypatch.setenv("XIANGHUA_ENGINE_REPO", "env/repo")
    cfg = make_cfg(fresh, engine_repo="conf/repo")
    assert cfg.engine_repo == "conf/repo"
    cfg2 = make_cfg(fresh)
    assert cfg2.engine_repo == "env/repo"


def test_uv_exe_prefers_runtime_root(fresh, tmp_path):
    exe = fresh.parent / "runtime" / "python.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    (exe.parent / "uv.exe").write_bytes(b"x")
    cfg = make_cfg(fresh)
    assert cfg.uv_exe == exe.parent / "uv.exe"


# ---------------------------------------------------------------- 资产注册与状态

def test_asset_rows_without_engine_repo(fresh):
    bootstrap_assets.configure(make_cfg(fresh), log_hook=lambda _m: None)
    assert list(bootstrap_assets.asset_rows().keys()) == ["ffmpeg", "whisper", "sensevoice"]


def test_asset_rows_with_engine_repo(fresh):
    bootstrap_assets.configure(make_cfg(fresh, engine_repo="space/engine"), log_hook=lambda _m: None)
    rows = bootstrap_assets.asset_rows()
    assert list(rows.keys()) == ["ffmpeg", "whisper", "sensevoice", "engine"]
    assert rows["engine"]["kind"] == "modelscope"


def test_dl_status_present_detection(fresh):
    cfg = make_cfg(fresh)
    bootstrap_assets.configure(cfg, log_hook=lambda _m: None)

    # ffmpeg：bin 下有 ffmpeg.exe 即就绪
    cfg.bin_dir.mkdir(parents=True, exist_ok=True)
    (cfg.bin_dir / "ffmpeg.exe").write_bytes(b"x")

    # whisper：平铺结构
    w = cfg.data_home / ".guangpu_webui" / "models" / "models" / "Systran--faster-whisper-large-v3"
    w.mkdir(parents=True, exist_ok=True)
    for name in bootstrap_assets.ASSET_SPECS["whisper"]["files"]:
        (w / name).write_bytes(b"x")

    # sensevoice：snapshots/<hash> 结构
    sv = (cfg.data_home / ".guangpu_webui" / "models" / "models" /
          "iic--SenseVoiceSmall" / "snapshots" / "master")
    sv.mkdir(parents=True, exist_ok=True)
    for name in bootstrap_assets.ASSET_SPECS["sensevoice"]["files"]:
        (sv / name).write_bytes(b"x")

    status = {row["key"]: row for row in bootstrap_assets.dl_status()}
    assert status["ffmpeg"]["present"] is True
    assert status["whisper"]["present"] is True
    assert status["sensevoice"]["present"] is True
    for row in status.values():
        assert set(row) == {"key", "label", "present", "stage", "ok", "got", "total", "note", "error"}
        assert row["stage"] == "idle"


def test_dl_status_snapshots_dir_without_files_not_present(fresh):
    bootstrap_assets.configure(make_cfg(fresh), log_hook=lambda _m: None)
    status = {row["key"]: row for row in bootstrap_assets.dl_status()}
    assert status["whisper"]["present"] is False
    assert status["whisper"]["stage"] == "idle"


def test_dl_start_guards(fresh):
    bootstrap_assets.configure(make_cfg(fresh), log_hook=lambda _m: None)
    bootstrap_assets.dl_start("nope")  # 未知项：静默返回
    assert bootstrap_assets._DL_STATE == {}
    # 已在运行：不重复开线程
    bootstrap_assets._DL_STATE["ffmpeg"] = {"key": "ffmpeg", "label": "", "stage": "running",
                                            "ok": None, "got": 0, "total": 0, "note": "", "error": ""}
    bootstrap_assets.dl_start("ffmpeg")
    assert bootstrap_assets._DL_STATE["ffmpeg"]["stage"] == "running"


def test_dl_start_retries_after_failure_but_not_after_success(fresh, monkeypatch):
    """2026-11-30 审计：失败态必须能重跑，否则引导页「下载」按钮是死点击。

    失败时 _install_item 也会把 stage 置成 done（ok=False），旧守卫只看
    stage 就永久拒绝重跑；修复后仅「运行中」与「已成功」幂等。
    """
    bootstrap_assets.configure(make_cfg(fresh), log_hook=lambda _m: None)
    threads = []

    class _FakeThread:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.started = False

        def start(self):
            self.started = True

    def fake_thread(**kwargs):
        thread = _FakeThread(**kwargs)
        threads.append(thread)
        return thread

    monkeypatch.setattr(bootstrap_assets.threading, "Thread", fake_thread)

    # 上一次失败 → 允许重跑，且新状态回到 running（.part 续传不丢进度）
    bootstrap_assets._DL_STATE["ffmpeg"] = {"key": "ffmpeg", "label": "", "stage": "done",
                                            "ok": False, "got": 0, "total": 0,
                                            "note": "", "error": "boom"}
    bootstrap_assets.dl_start("ffmpeg")
    assert len(threads) == 1 and threads[0].started
    assert bootstrap_assets._DL_STATE["ffmpeg"]["stage"] == "running"
    assert bootstrap_assets._DL_STATE["ffmpeg"]["ok"] is None

    # 上一次已成功 → 保持幂等，不重复下载
    bootstrap_assets._DL_STATE["whisper"] = {"key": "whisper", "label": "", "stage": "done",
                                             "ok": True, "got": 1, "total": 1,
                                             "note": "", "error": ""}
    bootstrap_assets.dl_start("whisper")
    assert len(threads) == 1


# ---------------------------------------------------------------- 断点续传下载

def test_download_resumable_file_url(fresh, tmp_path):
    bootstrap_assets.configure(make_cfg(fresh), log_hook=lambda _m: None)
    src = tmp_path / "src.bin"
    payload = b"0123456789" * 100
    src.write_bytes(payload)
    dest = tmp_path / "out" / "dest.bin"
    dest.parent.mkdir(parents=True, exist_ok=True)  # 生产调用方均先 mkdir，此处同约定
    state = {"got": 0, "total": 0}
    bootstrap_assets.download_resumable(src.as_uri(), dest, state)
    assert dest.read_bytes() == payload
    assert state["got"] == len(payload)
    assert state["total"] == len(payload)
    assert not dest.with_suffix(dest.suffix + ".part").exists()  # .part 已转正


def test_engine_skip_list():
    assert bootstrap_assets._engine_skip("docs/x.md")
    assert bootstrap_assets._engine_skip(".github/workflows/ci.yml")
    assert bootstrap_assets._engine_skip("webui.py")
    assert bootstrap_assets._engine_skip("deep/nested/api.py")      # 文件名命中
    assert bootstrap_assets._engine_skip("Colab-Inference.ipynb")
    assert not bootstrap_assets._engine_skip("GPT_SoVITS/text/chinese.py")
    assert not bootstrap_assets._engine_skip("tools/slice_audio.py")


# ---------------------------------------------------------------- 引擎完整性判据（P0）

def _write_sanity_files(root):
    for rel in bootstrap_assets.ENGINE_SANITY_FILES:
        path = root.joinpath(*rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")


def test_engine_present_requires_completion_marker(fresh):
    """R4 空白机 e2e 抓到两次假就绪：

    1) 只判权重：ModelScope 清单按上传顺序下发，s1v3/s2Gv2Pro 落在前 140 个文件里，
       82% 的引擎就显示「已就绪」并放行进入 → 预热 ModuleNotFoundError；
    2) 只判「结构齐 + 无 .part 残片」：下载器按文件串行落盘，两次文件之间被杀时
       一个残片都没有，175/293 个文件的半截引擎照样能骗过。

    所以判据只剩「下载完成标记」（外加几份最小文件防标记残留）。
    """
    cfg = make_cfg(fresh, engine_repo="space/engine")
    bootstrap_assets.configure(cfg, log_hook=lambda _m: None)
    root = cfg.data_home / "GPT-SoVITS"

    status = {row["key"]: row for row in bootstrap_assets.dl_status()}
    assert status["engine"]["present"] is False          # 空目录 ≠ 就绪

    _write_sanity_files(root)
    status = {row["key"]: row for row in bootstrap_assets.dl_status()}
    assert status["engine"]["present"] is False          # 权重齐但没下完（无标记）→ 未就绪
    assert not (root / bootstrap_assets.ENGINE_MARKER).exists()

    assert bootstrap_assets.write_engine_marker(root) is True
    status = {row["key"]: row for row in bootstrap_assets.dl_status()}
    assert status["engine"]["present"] is True           # 标记 + 最小文件 = 就绪


def test_engine_marker_without_files_is_not_ready(fresh):
    """标记还在但树被删/被杀软隔离：不能据此显示就绪。"""
    cfg = make_cfg(fresh, engine_repo="space/engine")
    bootstrap_assets.configure(cfg, log_hook=lambda _m: None)
    root = cfg.data_home / "GPT-SoVITS"
    root.mkdir(parents=True, exist_ok=True)
    assert bootstrap_assets.write_engine_marker(root) is True

    status = {row["key"]: row for row in bootstrap_assets.dl_status()}
    assert status["engine"]["present"] is False


def test_resume_candidates_includes_partial_engine_without_marker(fresh):
    """半截引擎（有文件、无标记、可能一个 .part 都没有）也要自动续传/核对。"""
    cfg = make_cfg(fresh, engine_repo="space/engine")
    bootstrap_assets.configure(cfg, log_hook=lambda _m: None)
    root = cfg.data_home / "GPT-SoVITS"
    (root / "GPT_SoVITS").mkdir(parents=True)
    (root / "GPT_SoVITS" / "utils.py").write_bytes(b"x")

    assert "engine" in bootstrap_assets.resume_candidates()

    _write_sanity_files(root)
    bootstrap_assets.write_engine_marker(root)
    assert "engine" not in bootstrap_assets.resume_candidates()


def test_install_engine_writes_completion_marker(fresh, monkeypatch):
    """下载器收尾必须写完成标记；写完后 present 立刻变 True。"""
    cfg = make_cfg(fresh, engine_repo="space/engine")
    bootstrap_assets.configure(cfg, log_hook=lambda _m: None)
    monkeypatch.setattr(
        bootstrap_assets, "_ms_api",
        lambda repo, path="repo/files": {"Data": {"Files": [
            {"Type": "blob", "Path": "GPT_SoVITS/pretrained_models/s1v3.ckpt", "Size": 2},
        ]}},
    )

    def fake_download(url, dest, state):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"xy")

    monkeypatch.setattr(bootstrap_assets, "download_auto", fake_download)
    state = {"key": "engine", "label": "", "stage": "running", "ok": None,
             "got": 0, "total": 0, "note": "", "error": ""}
    bootstrap_assets._install_engine(bootstrap_assets.asset_rows()["engine"], state)

    root = cfg.data_home / "GPT-SoVITS"
    assert (root / bootstrap_assets.ENGINE_MARKER).is_file()
    _write_sanity_files(root)          # 最小文件是本测试没下载的，补上以验证判据
    assert bootstrap_assets.engine_present(root) is True

# ---------------------------------------------------------------- 临时残片清理（P2）

def test_cleanup_parts_covers_both_naming_schemes(tmp_path):
    dest = tmp_path / "model.bin"
    dest.write_bytes(b"final")
    (tmp_path / "model.bin.part").write_bytes(b"p" * 10)
    (tmp_path / "model.bin.part0").write_bytes(b"q" * 20)
    (tmp_path / "model.bin.assembling").write_bytes(b"r" * 30)
    unrelated = tmp_path / "model.bin.config.json"
    unrelated.write_bytes(b"{}")

    assert bootstrap_assets.part_residue(dest) == 60     # 三种残片都要被认出来
    assert bootstrap_assets.cleanup_parts(dest) == 60
    assert dest.read_bytes() == b"final"
    assert unrelated.exists()                            # 不碰无关文件
    assert bootstrap_assets.part_residue(dest) == 0


def test_resume_candidates_finds_partial_asset(fresh, tmp_path):
    """断点续传承诺：有 .part 残片且未就绪的资产要被自动续传（每会话一次）。"""
    cfg = make_cfg(fresh)
    bootstrap_assets.configure(cfg, log_hook=lambda _m: None)
    dest_dir = bootstrap_assets.ASSET_SPECS["whisper"]["dest_dir"]
    dest_dir.mkdir(parents=True, exist_ok=True)
    (dest_dir / "model.bin.part0").write_bytes(b"x" * 42)

    assert bootstrap_assets.resume_candidates() == ["whisper"]

    # 文件齐了（present）就不再续传
    for name in bootstrap_assets.ASSET_SPECS["whisper"]["files"]:
        (dest_dir / name).write_bytes(b"x")
    assert bootstrap_assets.resume_candidates() == []


# ---------------------------------------------------------------- 进度只增不减（P1）

def test_install_engine_progress_is_cumulative(fresh, monkeypatch):
    """引擎 294 个文件逐文件下载时，累计 got 只增不减、total 恒为清单总量。

    旧实现把同一个 state 交给每个文件的下载函数，单文件一开跑累计进度就被覆盖
    成"当前文件进度"，行内体积每换一个文件掉回 0。
    """
    cfg = make_cfg(fresh, engine_repo="space/engine")
    bootstrap_assets.configure(cfg, log_hook=lambda _m: None)
    sizes = {"GPT_SoVITS/a.ckpt": 300, "GPT_SoVITS/b.pth": 200, "GPT_SoVITS/c.yaml": 100}
    monkeypatch.setattr(bootstrap_assets, "_ms_api", lambda repo, path="repo/files": {
        "Data": {"Files": [{"Type": "blob", "Path": rel, "Size": size}
                           for rel, size in sizes.items()]}})

    seen = []

    def fake_download_auto(url, dest, state):
        # 数字节进度：中途写一半，结束时写满（模拟真实下载函数对 state 的写入）
        state["got"] = 50
        state["total"] = 100
        seen.append(dict(state))
        state["got"] = 100
        state["total"] = 100

    monkeypatch.setattr(bootstrap_assets, "download_auto", fake_download_auto)
    state = {"key": "engine", "label": "", "stage": "running", "ok": None,
             "got": 0, "total": 0, "note": "", "error": ""}
    bootstrap_assets._install_engine(bootstrap_assets.asset_rows()["engine"], state)

    # 单文件下载函数看到的是自己的临时视图，累计进度不被它改坏
    assert all(s["total"] == 100 for s in seen)
    assert state["got"] == state["total"] == 600          # 300 + 200 + 100


def test_friendly_error_translates_disk_full():
    exc = OSError(28, "No space left on device")
    msg = bootstrap_assets._friendly_error(exc)
    assert "磁盘空间不足" in msg and "续传" in msg


def test_stall_guard_flags_trickle_but_not_healthy(monkeypatch):
    """涓流连接（1KB/s）要判停滞；正常速率（1MB/s）不许误报。

    只看「有没有新字节」抓不到涓流：read1 每次都有数据、socket timeout 永不触发，
    进度定格却一直在"下载"。
    """
    clock = [0.0]
    monkeypatch.setattr(bootstrap_assets.time, "monotonic", lambda: clock[0])

    trickle = bootstrap_assets._StallGuard(limit=90, min_rate=bootstrap_assets.STALL_MIN_RATE)
    for _ in range(90):
        clock[0] += 1.0
        trickle.feed(1024)          # 1KB/s
    with pytest.raises(bootstrap_assets.DownloadStalled):
        trickle.check()

    clock[0] = 0.0
    healthy = bootstrap_assets._StallGuard(limit=90, min_rate=bootstrap_assets.STALL_MIN_RATE)
    for _ in range(90):
        clock[0] += 1.0
        healthy.feed(1024 * 1024)   # 1MB/s
    healthy.check()                 # 不抛

    # 慢速但可用（200KB/s）不许误杀
    clock[0] = 0.0
    slow_ok = bootstrap_assets._StallGuard(limit=90, min_rate=bootstrap_assets.STALL_MIN_RATE)
    for _ in range(90):
        clock[0] += 1.0
        slow_ok.feed(200 * 1024)
    slow_ok.check()

# ---------------------------------------------------------------- R4 空白机 e2e 回归（2026-12-01）

def test_multi_file_asset_installs_and_accumulates_progress(fresh, monkeypatch):
    """多文件资产必须能装完，且累计进度按文件递增。

    R4 空白机 e2e 抓到：`_safe(target.stat().st_size, 0)` 把 int 传给「要可调用对象」的
    `_safe`，第二个文件必抛 `TypeError: 'int' object is not callable` —— whisper /
    SenseVoice 都是多文件资产，于是空白机永远进不去（SenseVoice 是必需项）。
    """
    cfg = make_cfg(fresh)
    bootstrap_assets.configure(cfg)

    def fake_download(url, dest, state):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x" * 10)
        state["got"] = 10
        state["total"] = 10

    monkeypatch.setattr(bootstrap_assets, "download_auto", fake_download)
    bootstrap_assets._DL_STATE["sensevoice"] = {
        "key": "sensevoice", "label": "", "stage": "running", "ok": None,
        "got": 0, "total": 0, "note": "", "error": "",
    }
    bootstrap_assets._install_item("sensevoice")
    state = bootstrap_assets._DL_STATE["sensevoice"]
    files = bootstrap_assets.ASSET_SPECS["sensevoice"]["files"]

    assert state["stage"] == "done"
    assert state["ok"] is True
    assert state["error"] == ""
    assert state["got"] == 10 * len(files)          # 累计值随文件递增，不是最后一个文件的值
    assert state["total"] == 10 * len(files)


def test_open_uses_fresh_proxy_snapshot(monkeypatch):
    """每次请求都重建 opener：代理是构建时快照，缓存住会让「关梯子后点重试」永远失败。

    R4 空白机 e2e 实际撞到：关掉代理后引擎重试一直报 WinError 10061，直连却正常。
    """
    calls = []

    class FakeResp:
        status = 200
        headers = {}

        def read(self, *a):
            return b"ok"

        def read1(self, *a):
            return b"ok"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class FakeOpener:
        def open(self, req, timeout=None):
            calls.append(req.full_url)
            return FakeResp()

    import urllib.request as ur

    monkeypatch.setattr(ur, "build_opener", lambda *handlers: FakeOpener())
    req = bootstrap_assets._request("http://example.invalid/a")
    bootstrap_assets._open(req, 5)
    bootstrap_assets._open(req, 5)
    assert len(calls) == 2          # 两次请求 → 两次构建（不是缓存的同一个 opener）

def test_opener_follows_308_redirect(fresh):
    """hf-mirror 现在用 308 跳转；Python 3.10 的 urllib 默认不跟，必须由 _OPENER 跟随。"""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server 约定
            if self.path == "/a":
                self.send_response(308)
                self.send_header("Location", "/b")
                self.end_headers()
            else:
                payload = b"hello"
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        def log_message(self, *args):  # noqa: D401 - 静音测试服务器
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        req = bootstrap_assets._request(f"http://127.0.0.1:{server.server_port}/a")
        with bootstrap_assets._open(req, 5) as resp:
            assert resp.status == 200
            assert resp.read() == b"hello"
    finally:
        server.shutdown()
        server.server_close()



