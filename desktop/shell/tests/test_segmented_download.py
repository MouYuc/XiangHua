"""分段多连接下载回归（多线程同步下载能力）：

本地 Range 服务器（真实 HTTP，支持 Range/206）驱动 download_segmented /
download_auto：分段拼接、进度聚合、断点续传（预置残段后重下）、
小文件回落单连接。绝不碰真实网络。
"""

import io
import sys
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SHELL_DIR = Path(__file__).resolve().parents[1]
if str(SHELL_DIR) not in sys.path:
    sys.path.insert(0, str(SHELL_DIR))

import bootstrap_assets  # noqa: E402

_PAYLOAD = bytes((i * 37 + 11) % 256 for i in range(300 * 1024))  # 300KB（分段阈值内可强制分段）
_SERVER_PORT = 7891
_NO_RANGE_PORT = 7892
_CFG_RESET = bootstrap_assets._CFG


class _RangeHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 静默
        pass

    def do_GET(self):
        total = len(_PAYLOAD)
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            first, _, last = rng.split("=", 1)[1].partition("-")
            start = int(first)
            end = int(last) if last else total - 1
            chunk = _PAYLOAD[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{start + len(chunk) - 1}/{total}")
            self.send_header("Content-Length", str(len(chunk)))
            self.end_headers()
            self.wfile.write(chunk)
        else:
            self.send_response(200)
            self.send_header("Content-Length", str(total))
            self.end_headers()
            self.wfile.write(_PAYLOAD)


class _NoRangeHandler(_RangeHandler):
    """无视 Range，永远 200 + 全量：模拟剥掉 Range 头的反代/CDN。"""

    def do_GET(self):
        total = len(_PAYLOAD)
        self.send_response(200)
        self.send_header("Content-Length", str(total))
        self.end_headers()
        self.wfile.write(_PAYLOAD)


def setUpModule():
    bootstrap_assets._CFG = bootstrap_assets.ShellConfig(
        preview_dir=Path("."), workdir=Path("."), python_exe=Path("x"), uv_exe=Path("x"),
        bin_dir=Path("."), data_home=Path("."), engine_repo="", conf_path=None)
    bootstrap_assets.DL_CONNECTIONS = 4
    bootstrap_assets.SEGMENT_MIN_BYTES = 64 * 1024  # 强制 300KB 载荷走分段
    _server = ThreadingHTTPServer(("127.0.0.1", _SERVER_PORT), _RangeHandler)
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    globals()["_server"] = _server
    _no_range = ThreadingHTTPServer(("127.0.0.1", _NO_RANGE_PORT), _NoRangeHandler)
    threading.Thread(target=_no_range.serve_forever, daemon=True).start()
    globals()["_no_range"] = _no_range


def tearDownModule():
    bootstrap_assets._CFG = _CFG_RESET
    bootstrap_assets.SEGMENT_MIN_BYTES = 64 * 1024 * 1024
    bootstrap_assets._NO_SEGMENT_HOSTS.clear()
    if "_server" in globals():
        globals()["_server"].shutdown()
    if "_no_range" in globals():
        globals()["_no_range"].shutdown()


def _url() -> str:
    return f"http://127.0.0.1:{_SERVER_PORT}/model.bin"


class SegmentedDownloadTests(unittest.TestCase):
    def test_segmented_assembles_and_progress(self):
        dest = Path(self._tmp()) / "out.bin"
        dest.parent.mkdir(parents=True, exist_ok=True)
        state = {"got": 0, "total": 0}
        bootstrap_assets.download_segmented(_url(), dest, state, connections=4)
        self.assertEqual(dest.read_bytes(), _PAYLOAD)
        self.assertEqual(state["got"], len(_PAYLOAD))
        self.assertEqual(state["total"], len(_PAYLOAD))
        self.assertFalse(list(dest.parent.glob("*.part*")))  # 段文件已清理

    def test_resume_from_partial_parts(self):
        dest = Path(self._tmp()) / "out2.bin"
        dest.parent.mkdir(parents=True, exist_ok=True)
        # 预置第 0 段的部分进度（模拟上次中断）
        part0 = dest.with_suffix(dest.suffix + ".part0")
        seg = len(_PAYLOAD) // 4
        part0.write_bytes(_PAYLOAD[: seg // 2])
        state = {"got": 0, "total": 0}
        bootstrap_assets.download_segmented(_url(), dest, state, connections=4)
        self.assertEqual(dest.read_bytes(), _PAYLOAD)  # 续传后拼接结果完整

    def test_download_auto_fallbacks_to_resumable_for_small(self):
        dest = Path(self._tmp()) / "small.bin"
        dest.parent.mkdir(parents=True, exist_ok=True)
        state = {"got": 0, "total": 0}
        # 300KB < 阈值 64MB（真实默认）→ 走单连接（此处临时把阈值调大验证回落路径，
        # 用 try/finally 还原，避免污染后续用例）
        original = bootstrap_assets.SEGMENT_MIN_BYTES
        bootstrap_assets.SEGMENT_MIN_BYTES = 64 * 1024 * 1024
        try:
            bootstrap_assets.download_auto(_url(), dest, state)
        finally:
            bootstrap_assets.SEGMENT_MIN_BYTES = original
        self.assertEqual(dest.read_bytes(), _PAYLOAD)

    def test_range_ignored_falls_back_to_single_connection(self):
        """源站剥掉 Range（一律 200）时必须回落单连接。

        旧实现注释声称会回落、代码直接 raise：>64MB 的大文件在这种源站上必然
        失败，重试永远同一个错。这里钉死「回落后下载成功 + 记住该 host」。
        """
        dest = Path(self._tmp()) / "norange.bin"
        dest.parent.mkdir(parents=True, exist_ok=True)
        state = {"got": 0, "total": 0}
        url = f"http://127.0.0.1:{_NO_RANGE_PORT}/model.bin"
        bootstrap_assets.download_auto(url, dest, state)
        self.assertEqual(dest.read_bytes(), _PAYLOAD)
        host = f"127.0.0.1:{_NO_RANGE_PORT}"
        self.assertIn(host, bootstrap_assets._NO_SEGMENT_HOSTS)
        self.assertFalse(list(dest.parent.glob("*.part*")))   # 残片已清

    def test_range_ignored_second_file_skips_segmented_attempt(self):
        """同一 host 已记入「不支持分段」→ 第二个文件直接单连接（不再白失败一轮）。"""
        bootstrap_assets._NO_SEGMENT_HOSTS.add(f"127.0.0.1:{_NO_RANGE_PORT}")
        dest = Path(self._tmp()) / "norange2.bin"
        dest.parent.mkdir(parents=True, exist_ok=True)
        state = {"got": 0, "total": 0}
        bootstrap_assets.download_auto(
            f"http://127.0.0.1:{_NO_RANGE_PORT}/second.bin", dest, state)
        self.assertEqual(dest.read_bytes(), _PAYLOAD)

    def setUp(self):
        # 每个用例都从「分段阈值=64KB」开始，消除用例间泄漏（此前泄漏让两个
        # 分段用例其实一直在跑单连接回落，等于没测到分段）。
        bootstrap_assets.SEGMENT_MIN_BYTES = 64 * 1024
        bootstrap_assets.DL_CONNECTIONS = 4

    def _tmp(self) -> str:
        import tempfile

        return tempfile.mkdtemp(prefix="segdl-")
