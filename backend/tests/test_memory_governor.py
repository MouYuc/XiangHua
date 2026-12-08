"""内存治理回归（治理①②③）：全部 stub 单例，绝不加载真模型。

whisper 空闲卸载用 0.2s 的 IDLE_UNLOAD_SECONDS + 时间断言；训练钩子用 patch
memory_governor 记录调用；/api/memory 端点只验契约形状。
"""

import io
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.services import memory_governor, whisper_cache
from backend.services.core import READBACK_JUDGE, SYNTHESIS_BACKEND


class MemoryGovernorSnapshotTests(unittest.TestCase):
    def test_snapshot_shape(self):
        snap = memory_governor.snapshot()
        self.assertEqual(set(snap), {"commit_mb", "engine", "readback", "whisper"})
        self.assertIn(snap["engine"]["status"], {"idle", "warming", "ready", "failed"})
        self.assertIn("resident", snap["whisper"])
        self.assertIn("available", snap["readback"])


class UnloadTests(unittest.TestCase):
    def test_unload_calls_each_resident(self):
        calls = []
        with patch.object(SYNTHESIS_BACKEND, "unload", side_effect=lambda: calls.append("engine") or {"status": "idle"}), \
             patch.object(READBACK_JUDGE, "unload", side_effect=lambda: calls.append("readback") or True), \
             patch.object(whisper_cache, "unload_whisper", side_effect=lambda: calls.append("whisper") or True):
            result = memory_governor.unload()
        self.assertEqual(calls, ["engine", "readback", "whisper"])
        self.assertIn("commit_mb", result)

    def test_unload_targets_filter(self):
        calls = []
        with patch.object(SYNTHESIS_BACKEND, "unload", side_effect=lambda: calls.append("engine") or {}), \
             patch.object(READBACK_JUDGE, "unload", side_effect=lambda: calls.append("readback") or True), \
             patch.object(whisper_cache, "unload_whisper", side_effect=lambda: calls.append("whisper") or True):
            memory_governor.unload(["whisper"])
        self.assertEqual(calls, ["whisper"])

    def test_readback_unload_resets_retry_window(self):
        judge = READBACK_JUDGE.__class__()
        judge._model = object()
        judge._cer = object()
        judge._attempted = True
        self.assertTrue(judge.unload())
        self.assertIsNone(judge._model)
        self.assertIsNone(judge._cer)
        self.assertFalse(judge._attempted)  # 下次合成可重新懒加载
        self.assertFalse(judge.unload())    # 无驻留返回 False

    def test_engine_unload_resets_state(self):
        with patch.object(SYNTHESIS_BACKEND, "_lock", threading.RLock()):
            SYNTHESIS_BACKEND._pipeline = object()
            SYNTHESIS_BACKEND._root = " somewhere "
            SYNTHESIS_BACKEND._warmup = {"status": "ready", "message": "", "error": ""}
            before = SYNTHESIS_BACKEND.unload()
            self.assertEqual(before["status"], "ready")
            self.assertIsNone(SYNTHESIS_BACKEND._pipeline)
            self.assertEqual(SYNTHESIS_BACKEND.warmup_status()["status"], "idle")


class WhisperIdleUnloadTests(unittest.TestCase):
    def setUp(self):
        self._orig_seconds = whisper_cache.IDLE_UNLOAD_SECONDS
        whisper_cache.IDLE_UNLOAD_SECONDS = 0.2

    def tearDown(self):
        whisper_cache.unload_whisper()
        whisper_cache._cancel_idle_unload()
        whisper_cache._idle_timer = None
        whisper_cache.IDLE_UNLOAD_SECONDS = self._orig_seconds

    def test_transcribe_arms_idle_unload(self):
        calls = []
        with patch.object(whisper_cache, "load_whisper", lambda name: _FakeWhisper()), \
             patch.object(whisper_cache, "unload_whisper", side_effect=lambda: calls.append(1)), \
             patch.object(whisper_cache, "_cancel_idle_unload", lambda: None):
            whisper_cache.transcribe(io.BytesIO(b"fake"), model="large-v3")
        self.assertEqual(len(calls), 0)  # 尚未到时
        time.sleep(0.35)
        self.assertEqual(len(calls), 1)  # 空闲到时 → 卸载执行

    def test_load_cancels_pending_unload(self):
        # 机制直验：arm 挂定时器 → cancel 清空（真实 load_whisper 的第一件事就是 cancel）
        whisper_cache.IDLE_UNLOAD_SECONDS = 10.0
        whisper_cache._arm_idle_unload()
        self.assertIsNotNone(whisper_cache._idle_timer)
        whisper_cache._cancel_idle_unload()
        self.assertIsNone(whisper_cache._idle_timer)


class _FakeWhisper:
    def transcribe(self, path, beam_size=1, vad_filter=False, language=None):
        def seg():
            yield types.SimpleNamespace(text="hello")

        return seg(), types.SimpleNamespace(duration=0.1)


class TrainingHookTests(unittest.TestCase):
    def test_prepare_and_restore_called_around_training(self):
        """训练会话生命周期：开始前卸载、结束后恢复。start_job 线程内完成。"""
        calls = []
        fake_cmds = [([sys.executable, "-c", "print('train' )"], ".", None)]
        with patch.object(memory_governor, "prepare_for_training",
                          side_effect=lambda: calls.append("prepare")), \
             patch.object(memory_governor, "restore_after_training",
                          side_effect=lambda: calls.append("restore")), \
             patch("backend.services.training.memory_governor", memory_governor):
            from backend.services import training

            training.start_job("train", "冒烟训练", fake_cmds)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                state = training.load_state()["steps"]["train"]
                if state.get("status") in ("done", "fail"):
                    break
                time.sleep(0.2)
        self.assertIn("prepare", calls)
        self.assertIn("restore", calls)
        # 顺序：先卸载后恢复
        self.assertLess(calls.index("prepare"), calls.index("restore"))


if __name__ == "__main__":
    unittest.main()
