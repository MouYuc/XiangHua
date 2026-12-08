"""ShellApi 回归（UX 冒烟发现的两条 bug 钉死）：
① enter_app 换窗后 _win 必须跟随新窗（否则桥关窗对死窗 no-op）；
② main 的互斥 socket 必须保引用（源码扫描断言）。

fake webview 注入：shell.py 顶层 import webview，测试先替换 sys.modules 再加载模块。
"""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

SHELL_DIR = Path(__file__).resolve().parents[1]


class FakeWindow:
    def __init__(self, **kw):
        self.kw = kw
        self.destroyed = False
        self.minimized = False
        self.resized = None
        self.navigated = None

    def destroy(self):
        self.destroyed = True

    def minimize(self):
        self.minimized = True

    def resize(self, w, h):
        self.resized = (w, h)

    def load_url(self, url):
        self.navigated = url


class FakeWebview(types.ModuleType):
    def __init__(self):
        super().__init__("webview")
        self.windows: list[FakeWindow] = []
        self.created: list[dict] = []

    def create_window(self, *a, **kw):
        kw["title"] = a[0] if a else kw.get("title")
        w = FakeWindow(**kw)
        self.windows.append(w)
        self.created.append(kw)
        return w

    def start(self, *a, **k):  # 测试不进 GUI 循环
        pass


@pytest.fixture()
def shell_mod(monkeypatch):
    fake = FakeWebview()
    monkeypatch.setitem(sys.modules, "webview", fake)
    spec = importlib.util.spec_from_file_location("shell_under_test", SHELL_DIR / "shell.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["shell_under_test"] = mod
    spec.loader.exec_module(mod)
    mod._FAKE_WEBVIEW = fake
    return mod


def test_enter_app_same_window_navigation(shell_mod):
    """UX 反馈改版：进入像话 = 同窗导航（不弹新窗）。桥在同窗跨源导航后重注入
    （spike S1 实证）。win_close 仍作用于同一个窗（壳生命周期归它管）。"""
    api = shell_mod.ShellApi(bootstrap_port=50000)
    win = shell_mod.webview.create_window(title="引导窗")
    api._win = win
    assert api.enter_app("http://127.0.0.1:7860/")["ok"] is True
    # 不弹新窗：create_window 仅引导窗这一次
    assert len(shell_mod.webview.created) == 1
    # 同窗：load_url 被调用到目标地址（FakeWindow 记录）
    assert win.navigated == "http://127.0.0.1:7860/"
    assert win.destroyed is False
    assert api._win is win
    api.win_close()
    assert win.destroyed is True


def test_enter_app_accepts_bootstrap_token_query(shell_mod):
    """进入地址带引导期 token（/?t=...）时白名单判定必须仍然通过。

    壳只做「127.0.0.1 + 数字端口」前缀校验；token 是 query 参数，不能因此被拒。
    """
    api = shell_mod.ShellApi(bootstrap_port=50000)
    win = shell_mod.webview.create_window(title="引导窗")
    api._win = win
    url = "http://127.0.0.1:7860/?t=abc_DEF-123"
    assert api.enter_app(url)["ok"] is True
    assert win.navigated == url


def test_enter_app_rejects_non_loopback(shell_mod):
    api = shell_mod.ShellApi(bootstrap_port=50000)
    api._win = shell_mod.webview.create_window(title="向导窗")
    for bad in ("http://127.0.0.1.evil.com/", "http://127.0.0.1:80@evil/",
                "http://localhost:7860/", "javascript:alert(1)", None, 12345,
                "http://127.0.0.1:abc/", "http://127.0.0.1:/"):
        assert api.enter_app(bad)["ok"] is False, bad
    assert len(shell_mod.webview.created) == 1        # 拒绝路径不得开新窗


def test_resize_to_clamps(shell_mod):
    api = shell_mod.ShellApi(bootstrap_port=50000)
    api._win = shell_mod.webview.create_window(title="向导窗")
    api.resize_to(500, 300)
    assert api._win.resized == (1024, 700)
    api.resize_to(1400, 900)
    assert api._win.resized == (1400, 900)


def test_single_instance_socket_keeps_reference():
    """UX 冒烟 bug ②：互斥 socket 必须存入变量（被 GC 会释放端口）。"""
    source = (SHELL_DIR / "shell.py").read_text(encoding="utf-8")
    assert "mutex = acquire_single_instance()" in source
    # 裸调用形态（不接引用）不得回归
    assert "if acquire_single_instance() is None" not in source
