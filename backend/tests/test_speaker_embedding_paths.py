"""speaker_embedding 的路径解析：架构目录必须跟随 checkpoint 所在的引擎树。

2026-12-01 现场：安装形态（引擎根 = 数据根 %LOCALAPPDATA%\\XiangHua\\GPT-SoVITS）
里 ``ERES2NET_DIR`` 写死 ``REPO_ROOT/GPT-SoVITS``，把分音任务打挂
（``ERes2NetV2 目录不存在：…\\app\\GPT-SoVITS\\GPT_SoVITS\\eres2net``）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.experiments.speaker_embedding import (
    DEFAULT_CHECKPOINT,
    ERES2NET_DIR,
    eres2net_dir_for,
)


def test_eres2net_dir_follows_checkpoint_tree():
    ckpt = Path(r"X:\engine-anywhere\GPT_SoVITS\pretrained_models\sv\a.ckpt")
    assert eres2net_dir_for(ckpt) == Path(r"X:\engine-anywhere\GPT_SoVITS\eres2net")


def test_default_eres2net_dir_matches_repo_layout():
    assert ERES2NET_DIR.parent.name == "GPT_SoVITS"
    assert ERES2NET_DIR.name == "eres2net"
    assert DEFAULT_CHECKPOINT.parents[2] == ERES2NET_DIR.parent


def test_media_analysis_requires_checkpoint():
    """checkpoint 缺失（引擎没下完）时给出可行动中文报错，而不是落回仓库布局。"""
    import threading

    import numpy as np

    from backend.services.media_analysis import MediaAnalysisMixin
    from backend.services.media_sessions import MediaIngestError

    svc = object.__new__(MediaAnalysisMixin)
    svc._embedder = None
    svc._embed_lock = threading.Lock()
    svc._checkpoint = None

    with pytest.raises(MediaIngestError) as exc:
        svc._embed(np.zeros(8, dtype="float32"), 16000)
    assert "ERes2NetV2" in str(exc.value)
