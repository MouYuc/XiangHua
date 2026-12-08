"""backend.infra.nltk_data：英文词性标注器数据的自动补齐。"""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path

import pytest

import backend.infra.nltk_data as nltk_data


@pytest.fixture()
def clean_state(monkeypatch, tmp_path):
    """隔离：数据根指向临时目录、重置模块级缓存与 NLTK_DATA、屏蔽内置副本。"""
    monkeypatch.setattr(nltk_data, "DATA_HOME", tmp_path, raising=False)
    monkeypatch.setenv("NLTK_DATA", "")
    monkeypatch.delenv("NLTK_DATA", raising=False)
    monkeypatch.setattr(nltk_data, "_ready", False)
    monkeypatch.setattr(
        nltk_data, "_bundled_zip", lambda: tmp_path / "assets" / "no_such.zip"
    )
    yield tmp_path
    monkeypatch.setattr(nltk_data, "_ready", False)


def _fake_urlopen(payload: bytes):
    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def handler(req, timeout=60):
        return Resp(payload)

    return handler


def _tagger_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "averaged_perceptron_tagger_eng/averaged_perceptron_tagger_eng.classes.json",
            '{"NN": 0}',
        )
    return buf.getvalue()


def test_register_inserts_nltk_data_path(clean_state, monkeypatch):
    fake_nltk = type("m", (), {"data": type("d", (), {"path": []})()})()
    monkeypatch.setitem(__import__("sys").modules, "nltk", fake_nltk)
    monkeypatch.setitem(__import__("sys").modules, "nltk.data", fake_nltk.data)

    nltk_data.register_nltk_path()

    root = str(clean_state / "nltk_data")
    assert os.environ.get("NLTK_DATA") == root
    assert fake_nltk.data.path == [root]


def test_ensure_skips_download_when_present(clean_state, monkeypatch):
    target = clean_state / "nltk_data" / "taggers" / "averaged_perceptron_tagger_eng"
    target.mkdir(parents=True)
    (target / "averaged_perceptron_tagger_eng.classes.json").write_text("{}", encoding="utf-8")

    def fail(req, timeout=60):
        raise AssertionError("数据已就位时不应发起下载")

    monkeypatch.setattr(nltk_data.urllib.request, "urlopen", fail)
    assert nltk_data.ensure() is True
    assert (target / "averaged_perceptron_tagger_eng.classes.json").is_file()


def test_ensure_downloads_and_extracts(clean_state, monkeypatch):
    monkeypatch.setattr(
        nltk_data.urllib.request, "urlopen", _fake_urlopen(_tagger_zip())
    )
    assert nltk_data.ensure() is True
    target: Path = clean_state / "nltk_data" / "taggers" / "averaged_perceptron_tagger_eng"
    assert (target / "averaged_perceptron_tagger_eng.classes.json").is_file()
    # .part 临时目录不残留
    assert not (target.parent / "averaged_perceptron_tagger_eng.part").exists()
    assert os.environ.get("NLTK_DATA") == str(clean_state / "nltk_data")
    assert nltk_data._ready is True


def test_ensure_failure_is_silent_false(clean_state, monkeypatch):
    def fail(req, timeout=60):
        raise OSError("网络不可达")

    monkeypatch.setattr(nltk_data.urllib.request, "urlopen", fail)
    assert nltk_data.ensure() is False
    assert not (clean_state / "nltk_data").exists()


def test_ensure_falls_back_to_second_url(clean_state, monkeypatch):
    calls: list[str] = []

    def handler(req, timeout=60):
        calls.append(req.full_url)
        if "raw.githubusercontent" not in req.full_url:
            raise OSError("第一源不可达")
        return _fake_urlopen(_tagger_zip())(req, timeout)

    monkeypatch.setattr(nltk_data.urllib.request, "urlopen", handler)
    assert nltk_data.ensure() is True
    assert len(calls) == 2


def test_ensure_prefers_bundled_zip_offline(clean_state, monkeypatch):
    """安装包内置副本：纯离线空白机也应补齐成功。"""
    bundled = clean_state / "assets" / "bundled.zip"
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(_tagger_zip())
    monkeypatch.setattr(nltk_data, "_bundled_zip", lambda: bundled)

    def fail(req, timeout=60):
        raise AssertionError("有内置副本时不应发起网络下载")

    monkeypatch.setattr(nltk_data.urllib.request, "urlopen", fail)
    assert nltk_data.ensure() is True
    target = clean_state / "nltk_data" / "taggers" / "averaged_perceptron_tagger_eng"
    assert (target / "averaged_perceptron_tagger_eng.classes.json").is_file()


def test_ensure_idempotent(clean_state, monkeypatch):
    monkeypatch.setattr(
        nltk_data.urllib.request, "urlopen", _fake_urlopen(_tagger_zip())
    )
    assert nltk_data.ensure() is True
    # 第二次直接短路，不再触碰网络（上面的 fake 只会成功，无法区分；
    # 改为把 urlopen 换成必然失败，若未短路则 ensure 会返回 False）。
    def fail(req, timeout=60):
        raise AssertionError("幂等短路失败，不应再次下载")

    monkeypatch.setattr(nltk_data.urllib.request, "urlopen", fail)
    assert nltk_data.ensure() is True
