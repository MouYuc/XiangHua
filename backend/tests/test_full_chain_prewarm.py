"""全链预热（2026-12-01 方案二）：读回判定随启动预热加载 + readiness 透出原因。"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.pipeline.synthesis import _ReadbackJudge


def test_prewarm_short_circuits_when_loaded():
    judge = _ReadbackJudge()
    judge._model = object()
    judge._cer = object()
    with patch.object(judge, "_ensure", side_effect=AssertionError("已加载时不应再加载")):
        status = judge.prewarm()
    assert status["available"] is True


def test_prewarm_records_reason_and_never_raises():
    judge = _ReadbackJudge()

    def fake_ensure() -> None:
        # 真实的 _ensure 自带保护、从不抛出；失败时置 attempted + reason。
        judge._attempted = True
        judge.reason = "FileNotFoundError: 缺模型"

    with patch.object(judge, "_ensure", side_effect=fake_ensure):
        status = judge.prewarm()
    assert status["available"] is False
    assert "缺模型" in status["reason"]


def test_prewarm_respects_retry_window():
    import time

    judge = _ReadbackJudge()
    judge._attempted = True
    judge._last_attempt_at = time.monotonic()  # 刚失败过，还在 300s 重试窗口内
    judge.prewarm()
    assert judge._model is None  # 窗口内不重试加载
    assert judge._attempted is True


class _FakeBackend:
    def __init__(self, warmup: dict) -> None:
        self._warmup = warmup

    def warmup_status(self) -> dict:
        return dict(self._warmup)

    def restart_required(self, cfg) -> bool:
        return False


class _FakeJudge:
    def __init__(self, state: dict) -> None:
        self._state = state

    def status(self) -> dict:
        return dict(self._state)


def _readiness_with(warmup: dict, judge_state: dict) -> dict:
    from backend.api.routers import system

    with patch.object(system.core, "SYNTHESIS_BACKEND", _FakeBackend(warmup)), \
         patch.object(system.core, "load_config", lambda: {}), \
         patch.object(system.core, "READBACK_JUDGE", _FakeJudge(judge_state)):
        return system.synthesis_readiness()


def test_ready_with_unavailable_judge_appends_reason():
    warmup = {"status": "ready", "message": "模型已就绪。", "error": ""}
    judge = {"available": False, "attempted": True, "reason": "FileNotFoundError: 缺模型"}
    data = _readiness_with(warmup, judge)
    assert data["status"] == "ready"
    assert "读回判定不可用" in data["message"]
    assert "缺模型" in data["message"]


def test_ready_with_good_judge_message_unchanged():
    warmup = {"status": "ready", "message": "模型已就绪。", "error": ""}
    judge = {"available": True, "attempted": True, "reason": ""}
    assert _readiness_with(warmup, judge)["message"] == "模型已就绪。"


def test_ready_before_attempt_has_no_judge_noise():
    """预热只做了引擎、判定还没试过时：不打扰用户。"""
    warmup = {"status": "ready", "message": "模型已就绪。", "error": ""}
    judge = {"available": False, "attempted": False, "reason": ""}
    assert _readiness_with(warmup, judge)["message"] == "模型已就绪。"
