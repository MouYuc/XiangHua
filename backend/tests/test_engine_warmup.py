"""Warm-up status semantics: "not downloaded yet" is not "broken".

The desktop installer is a thin shell: the engine tree and its weights only
appear minutes after the backend has already started. Reporting that startup
window as ``failed`` pinned 「引擎未就绪」 in the UI (the frontend stops polling
on ``failed``) even after the download had finished. These tests pin the two
different outcomes so the distinction cannot regress.
"""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.engine.tts import SynthesisBackend, _engine_files_ready


def _wait_for_warmup(backend: SynthesisBackend, timeout: float = 5.0) -> dict[str, str]:
    """Poll the background warm-up thread until it settles (or times out)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = backend.warmup_status()
        if status["status"] != "warming":
            return status
        time.sleep(0.02)
    return backend.warmup_status()


class EngineFilesReadyTests(unittest.TestCase):
    def test_empty_root_is_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            cfg = {
                "gpt_sovits_root": str(Path(home) / "GPT-SoVITS"),
                "gpt_model": str(Path(home) / "GPT-SoVITS" / "s1v3.ckpt"),
                "sovits_model": str(Path(home) / "GPT-SoVITS" / "s2Gv2Pro.pth"),
            }
            self.assertFalse(_engine_files_ready(cfg))

    def test_tree_without_weights_is_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            root = Path(home) / "GPT-SoVITS"
            (root / "GPT_SoVITS").mkdir(parents=True)
            cfg = {
                "gpt_sovits_root": str(root),
                "gpt_model": str(root / "s1v3.ckpt"),
                "sovits_model": str(root / "s2Gv2Pro.pth"),
            }
            self.assertFalse(_engine_files_ready(cfg))

    def test_complete_engine_is_ready(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            root = Path(home) / "GPT-SoVITS"
            (root / "GPT_SoVITS").mkdir(parents=True)
            (root / "s1v3.ckpt").write_bytes(b"ckpt")
            (root / "s2Gv2Pro.pth").write_bytes(b"pth")
            cfg = {
                "gpt_sovits_root": str(root),
                "gpt_model": str(root / "s1v3.ckpt"),
                "sovits_model": str(root / "s2Gv2Pro.pth"),
            }
            self.assertTrue(_engine_files_ready(cfg))


class EngineWarmupStatusTests(unittest.TestCase):
    def _cfg(self, home: str) -> dict[str, str]:
        root = Path(home) / "GPT-SoVITS"
        return {
            "gpt_sovits_root": str(root),
            "gpt_model": str(root / "s1v3.ckpt"),
            "sovits_model": str(root / "s2Gv2Pro.pth"),
        }

    def test_missing_engine_reports_idle_instead_of_failed(self) -> None:
        """First launch: the shell is still downloading, so the tree is absent."""
        with tempfile.TemporaryDirectory() as home:
            backend = SynthesisBackend()
            started = backend.start_warmup(self._cfg(home))
            self.assertEqual(started["status"], "warming")

            final = _wait_for_warmup(backend)
            self.assertEqual(final["status"], "idle")
            self.assertIn("尚未就绪", final["message"])
            # The underlying cause is still available for support/debugging.
            self.assertTrue(final["error"])

    def test_load_failure_with_weights_in_place_is_failed(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            cfg = self._cfg(home)
            root = Path(cfg["gpt_sovits_root"])
            (root / "GPT_SoVITS").mkdir(parents=True)
            Path(cfg["gpt_model"]).write_bytes(b"ckpt")
            Path(cfg["sovits_model"]).write_bytes(b"pth")

            backend = SynthesisBackend()
            with patch.object(backend, "ensure", side_effect=RuntimeError("boom")):
                backend.start_warmup(cfg)
                final = _wait_for_warmup(backend)

            self.assertEqual(final["status"], "failed")
            self.assertIn("模型预热失败", final["message"])
            self.assertIn("boom", final["error"])


class PrewarmExtraTests(EngineWarmupStatusTests):
    """全链预热（方案二）：引擎就绪后追加预热（如读回判定模型）。"""

    def _engine_ready_cfg(self, home: str) -> dict[str, str]:
        cfg = self._cfg(home)
        root = Path(cfg["gpt_sovits_root"])
        (root / "GPT_SoVITS").mkdir(parents=True)
        Path(cfg["gpt_model"]).write_bytes(b"ckpt")
        Path(cfg["sovits_model"]).write_bytes(b"pth")
        return cfg

    def test_prewarm_extra_runs_after_engine_ready(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            calls: list[str] = []
            backend = SynthesisBackend()
            with patch.object(backend, "ensure", return_value=None), \
                 patch.object(backend, "_prewarm_extra", side_effect=lambda: calls.append("prewarm")):
                backend.start_warmup(self._engine_ready_cfg(home))
                final = _wait_for_warmup(backend)
            self.assertEqual(final["status"], "ready")
            self.assertEqual(calls, ["prewarm"])

    def test_prewarm_failure_never_blocks_ready(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            backend = SynthesisBackend()
            with patch.object(backend, "ensure", return_value=None), \
                 patch.object(backend, "_prewarm_extra", side_effect=RuntimeError("judge boom")):
                backend.start_warmup(self._engine_ready_cfg(home))
                final = _wait_for_warmup(backend)
            self.assertEqual(final["status"], "ready")

    def test_prewarm_skipped_when_engine_fails(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            calls: list[str] = []
            backend = SynthesisBackend()
            with patch.object(backend, "ensure", side_effect=RuntimeError("boom")), \
                 patch.object(backend, "_prewarm_extra", side_effect=lambda: calls.append("prewarm")):
                backend.start_warmup(self._engine_ready_cfg(home))
                _wait_for_warmup(backend)
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
