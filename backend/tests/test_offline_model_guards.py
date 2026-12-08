"""模型缺失时的离线守卫：请求路径内绝不隐式发起 GB 级网络下载。

2026-12-01 安装形态审计：读回判定（SenseVoiceSmall）与转写（faster-whisper）
此前在本地模型缺失时静默回落到联网下载——用户跳过引导页下载后，首次合成/
入库会把请求卡死在模型下载上。守卫：给出可行动中文报错，联网兜底需显式
``XIANGHUA_ALLOW_MODEL_DOWNLOAD=1``。
"""

from __future__ import annotations

from unittest import mock

import pytest

import scripts.experiments.five_language_verify as flv
from backend.services import whisper_cache


@pytest.fixture()
def no_download_env(monkeypatch):
    monkeypatch.delenv("XIANGHUA_ALLOW_MODEL_DOWNLOAD", raising=False)
    monkeypatch.delenv("XIANGHUA_HOME", raising=False)
    monkeypatch.delenv("GUANGPU_WHISPER_DIR", raising=False)


def test_sensevoice_snapshot_none_when_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("XIANGHUA_HOME", str(tmp_path))
    assert flv._sensevoice_snapshot() is None


def test_sensevoice_snapshot_finds_master(tmp_path, monkeypatch):
    master = tmp_path / ".guangpu_webui" / "models" / "models" / "iic--SenseVoiceSmall" / "snapshots" / "master"
    master.mkdir(parents=True)
    monkeypatch.setenv("XIANGHUA_HOME", str(tmp_path))
    assert flv._sensevoice_snapshot() == master


def test_language_identifier_refuses_network_by_default(no_download_env, monkeypatch):
    monkeypatch.setattr(flv, "_sensevoice_snapshot", lambda: None)
    with pytest.raises(FileNotFoundError) as exc:
        flv.LanguageIdentifier()
    assert "SenseVoiceSmall" in str(exc.value)
    assert "XIANGHUA_ALLOW_MODEL_DOWNLOAD" in str(exc.value)


def test_whisper_cache_refuses_network_by_default(no_download_env, monkeypatch):
    monkeypatch.setattr(
        "scripts.run_whisper.resolve_local_model", lambda name: None
    )
    with pytest.raises(RuntimeError) as exc:
        whisper_cache.load_whisper("no-such-model-for-guard-test")
    assert "引导页" in str(exc.value)
    assert "XIANGHUA_ALLOW_MODEL_DOWNLOAD" in str(exc.value)


def test_whisper_cache_uses_local_model(no_download_env, monkeypatch, tmp_path):
    local = tmp_path / "Systran--faster-whisper-large-v3"
    local.mkdir()
    monkeypatch.setattr(
        "scripts.run_whisper.resolve_local_model", lambda name: local
    )
    captured: dict[str, object] = {}

    class FakeWhisper:
        def __init__(self, ref, device, compute_type):
            captured["ref"] = ref

    with mock.patch("faster_whisper.WhisperModel", FakeWhisper):
        whisper_cache.load_whisper("no-such-model-for-guard-test-2")
    assert captured["ref"] == str(local)
