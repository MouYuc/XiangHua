"""Task-state contracts at the manager and HTTP layers.

Covers the user-visible semantics that used to lie:

* a synthesis/dialogue job whose every line failed must end ``failed`` (not a green
  "done"), and a partially failed one must say how many lines failed;
* cancelled/failed jobs with produced lines can still export the episode, while a
  still-running job cannot;
* a missing reference audio is rejected *before* a job is created;
* ``POST /voice-cards/current/reset`` unbinds the current card;
* "跳过校对" backs the manual correction list up instead of clobbering it;
* re-uploading a recording with the same filename does not overwrite the original.
"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from backend import app as app_module
from backend.api import deps
from backend.api.routers import dialogue as dialogue_router
from backend.api.routers import synthesis as synthesis_router
from backend.api.routers import training as training_router
from backend.pipeline import synthesis as pipeline
from backend.services import config_store, core, job_registry_synthesis, training
from backend.services import dialogue as dialogue_service


def _wait_terminal(manager, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snapshot = manager.snapshot(job_id) or {}
        if snapshot.get("status") in {"done", "failed", "cancelled"}:
            return snapshot
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} did not reach a terminal state: {manager.snapshot(job_id)}")


def _write_wav(path: Path) -> Path:
    sf.write(str(path), 0.1 * np.sin(np.linspace(0, 1000, 8000)), 16000)
    return path


class SynthesisTerminalStateTests(unittest.TestCase):
    def setUp(self) -> None:
        from backend.services.synthesis_jobs import SYNTHESIS_JOBS

        self.jobs = SYNTHESIS_JOBS
        self.job_ids: list[str] = []
        self.addCleanup(self._forget)

    def _forget(self) -> None:
        with self.jobs._lock:
            for job_id in self.job_ids:
                self.jobs._jobs.pop(job_id, None)

    def _start(self, result: dict) -> dict:
        with mock.patch.object(core, "synthesize_lines", return_value=result):
            snapshot = self.jobs.start({}, "第一句\n第二句")
        self.job_ids.append(snapshot["job_id"])
        return _wait_terminal(self.jobs, snapshot["job_id"])

    def test_every_line_failed_ends_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = self._start(
                {
                    "output_dir": tmp,
                    "total": 2,
                    "completed": 0,
                    "outputs": [
                        {"text": "第一句", "file": "", "error": "RuntimeError: boom"},
                        {"text": "第二句", "file": "", "error": "RuntimeError: boom"},
                    ],
                }
            )
        self.assertEqual(snapshot["status"], "failed")
        self.assertIn("全部 2 句", snapshot["error"])

    def test_partial_failure_stays_done_but_names_the_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = self._start(
                {
                    "output_dir": tmp,
                    "total": 2,
                    "completed": 1,
                    "outputs": [
                        {"text": "第一句", "file": str(Path(tmp) / "001.wav"), "error": ""},
                        {"text": "第二句", "file": "", "error": "RuntimeError: boom"},
                    ],
                }
            )
        self.assertEqual(snapshot["status"], "done")
        self.assertIn("1 句失败", snapshot["message"])
        self.assertEqual(snapshot["completed"], 1)


class DialogueTerminalStateTests(unittest.TestCase):
    def test_manager_marks_all_failed_as_failed(self) -> None:
        manager = dialogue_service.DialogueJobManager(card_lookup=lambda _id: {})
        with mock.patch.object(
            dialogue_service.core, "synthesize_lines", side_effect=RuntimeError("boom")
        ):
            snapshot = manager.start("小明：你好\n小红：收到", {}, {})
        job_id = snapshot["job_id"]
        final = _wait_terminal(manager, job_id)
        self.assertEqual(final["status"], "failed")
        self.assertEqual(final["completed"], 0)
        self.assertIn("失败", final["error"])

    def test_registry_reports_legacy_all_failed_snapshot_as_failed(self) -> None:
        snapshot = {
            "job_id": "dlg_old",
            "status": "done",
            "total": 3,
            "completed": 0,
            "outputs": [{"file": "", "error": "x"} for _ in range(3)],
            "error": "",
            "message": "对话合成完成 0/3，其中 3 句失败。",
            "started_at": "2026-12-01 10:00:00",
            "updated_at": "2026-12-01 10:01:00",
        }
        with mock.patch.object(
            dialogue_service.DIALOGUE_JOBS, "list_snapshots", return_value=[snapshot]
        ):
            record = job_registry_synthesis.collect_dialogue(None)[0]
        self.assertEqual(record["status"], "failed")
        self.assertTrue(record["error"])


class SynthesisLeaseAttributionTests(unittest.TestCase):
    def test_pipeline_lease_carries_the_job_id(self) -> None:
        captured: dict = {}

        class _Lease:
            def __init__(self, *args, **kwargs) -> None:
                captured["args"] = args
                captured["kwargs"] = kwargs

            def __enter__(self):
                return None

            def __exit__(self, *_exc) -> bool:
                return False

        with mock.patch.object(pipeline, "GPU_ARBITER") as arbiter, mock.patch.object(
            pipeline, "run_locked", return_value={"total": 1}
        ), mock.patch.object(pipeline, "validate_synthesis_language_text"):
            arbiter.lease.side_effect = _Lease
            with pipeline.job_scope("synth_lease_1"):
                pipeline.synthesize_lines({"text_lang": "zh"}, "第一句", hooks=None)

        self.assertEqual(captured["args"][0], "synthesis")
        self.assertEqual(captured["kwargs"]["job_id"], "synth_lease_1")

    def test_lease_job_id_is_empty_outside_a_job(self) -> None:
        captured: dict = {}

        class _Lease:
            def __init__(self, *args, **kwargs) -> None:
                captured["kwargs"] = kwargs

            def __enter__(self):
                return None

            def __exit__(self, *_exc) -> bool:
                return False

        with mock.patch.object(pipeline, "GPU_ARBITER") as arbiter, mock.patch.object(
            pipeline, "run_locked", return_value={"total": 1}
        ), mock.patch.object(pipeline, "validate_synthesis_language_text"):
            arbiter.lease.side_effect = _Lease
            pipeline.synthesize_lines({"text_lang": "zh"}, "第一句", hooks=None)

        self.assertEqual(captured["kwargs"]["job_id"], "")


class ExportAfterCancelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app_module.create_app())
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out_dir = Path(self._tmp.name)
        self.audio = _write_wav(self.out_dir / "001.wav")

    def _snapshot(self, status: str, outputs: list[dict]) -> dict:
        return {
            "job_id": "synth_x",
            "status": status,
            "output_dir": str(self.out_dir),
            "outputs": outputs,
        }

    def test_cancelled_synthesis_can_export_what_succeeded(self) -> None:
        snapshot = self._snapshot(
            "cancelled",
            [
                {"text": "第一句", "file": str(self.audio), "duration": 0.5, "error": ""},
                {"text": "第二句", "file": "", "error": "cancelled"},
            ],
        )
        exported = {"line_count": 1, "failed": 0, "srt": "", "full": "", "stems": {}}
        with mock.patch.object(
            app_module.SYNTHESIS_JOBS, "snapshot", return_value=snapshot
        ), mock.patch.object(
            synthesis_router.batch_production, "export_episode", return_value=exported
        ), mock.patch.object(app_module.core, "register_download", lambda p: "f" * 32):
            response = self.client.post("/api/batch/export", json={"job_id": "synth_x"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("已取消", response.json()["message"])

    def test_running_synthesis_still_cannot_export(self) -> None:
        snapshot = self._snapshot(
            "running", [{"text": "第一句", "file": str(self.audio), "duration": 0.5, "error": ""}]
        )
        with mock.patch.object(app_module.SYNTHESIS_JOBS, "snapshot", return_value=snapshot):
            response = self.client.post("/api/batch/export", json={"job_id": "synth_x"})
        self.assertEqual(response.status_code, 409)

    def test_terminal_job_without_successful_lines_is_400(self) -> None:
        snapshot = self._snapshot("failed", [{"text": "第一句", "file": "", "error": "boom"}])
        with mock.patch.object(app_module.SYNTHESIS_JOBS, "snapshot", return_value=snapshot):
            response = self.client.post("/api/batch/export", json={"job_id": "synth_x"})
        self.assertEqual(response.status_code, 400)

    def test_cancelled_dialogue_can_export(self) -> None:
        snapshot = {
            "job_id": "dlg_x",
            "status": "cancelled",
            "output_dir": str(self.out_dir),
            "outputs": [{"speaker": "小明", "file": str(self.audio)}],
        }
        exported = {"line_count": 1, "failed": 0, "srt": "", "full": "", "stems": {}}
        with mock.patch.object(
            dialogue_service.DIALOGUE_JOBS, "snapshot", return_value=snapshot
        ), mock.patch.object(
            dialogue_router.batch_production, "export_episode", return_value=exported
        ), mock.patch.object(app_module.core, "register_download", lambda p: "f" * 32):
            response = self.client.post("/api/dialogue/export", json={"job_id": "dlg_x"})
        self.assertEqual(response.status_code, 200, response.text)


class SynthesisReferencePrecheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app_module.create_app())
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.backend = SimpleNamespace(warmup_status=lambda: {"status": "ready", "message": ""})

    def _post(self, ref_audio: str):
        config = {**core.default_config(), "ref_audio": ref_audio, "ref_text": "参考。"}
        prepared = SimpleNamespace(config=dict(config), text="你好。")
        fake_start = mock.Mock(return_value={"job_id": "synth_1", "outputs": []})
        with mock.patch.object(core, "SYNTHESIS_BACKEND", self.backend), mock.patch.object(
            core, "load_config", lambda: config
        ), mock.patch.object(
            deps, "apply_voice_selection", lambda *a, **kw: prepared
        ), mock.patch.object(app_module.SYNTHESIS_JOBS, "start", fake_start):
            response = self.client.post("/api/synthesis", json={"text": "你好。"})
        return response, fake_start

    def test_missing_reference_audio_is_rejected_before_starting(self) -> None:
        response, fake_start = self._post("")
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("参考音", response.json()["detail"])
        fake_start.assert_not_called()

    def test_nonexistent_reference_audio_is_rejected(self) -> None:
        response, fake_start = self._post(str(self.dir / "gone.wav"))
        self.assertEqual(response.status_code, 400, response.text)
        fake_start.assert_not_called()

    def test_existing_reference_audio_starts_the_job(self) -> None:
        response, fake_start = self._post(str(_write_wav(self.dir / "ref.wav")))
        self.assertEqual(response.status_code, 200, response.text)
        fake_start.assert_called_once()


class VoiceCardResetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config_file = Path(self._tmp.name) / "config.json"
        patcher = mock.patch.object(config_store, "CONFIG_FILE", self.config_file)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(app_module.create_app())

    def test_reset_clears_the_card_binding(self) -> None:
        core.save_config(
            {
                **core.default_config(),
                "voice_card_id": "vc_1",
                "voice_card_version": "2026-12-01.1",
                "style_id": "natural",
            }
        )

        response = self.client.post("/api/voice-cards/current/reset")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("解绑", response.json()["message"])
        saved = json.loads(self.config_file.read_text(encoding="utf-8"))
        for key in ("voice_card_id", "voice_card_version", "style_id"):
            self.assertNotIn(key, saved)
        self.assertEqual(response.json()["config"].get("voice_card_id"), None)
        # Idempotent: resetting again is not an error.
        self.assertEqual(self.client.post("/api/voice-cards/current/reset").status_code, 200)

    def test_reset_without_binding_is_harmless(self) -> None:
        response = self.client.post("/api/voice-cards/current/reset")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("无需解绑", response.json()["message"])


class TrainingUploadAndTranscriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "engine"
        (self.root / "GPT_SoVITS").mkdir(parents=True)
        self.config = {**core.default_config(), "gpt_sovits_root": str(self.root)}
        self.client = TestClient(app_module.create_app())
        patcher = mock.patch.object(core, "load_config", lambda: self.config)
        patcher.start()
        self.addCleanup(patcher.stop)
        state_patcher = mock.patch.object(
            training, "TRAIN_STATE_FILE", Path(self._tmp.name) / "train_state.json"
        )
        state_patcher.start()
        self.addCleanup(state_patcher.stop)

    def test_skip_transcript_backs_up_manual_corrections(self) -> None:
        asr = self.root / "custom_data" / "asr"
        asr.mkdir(parents=True, exist_ok=True)
        whisper = asr / "sliced_whisper.list"
        corrected = asr / "sliced_corrected.list"
        whisper.write_text("a.wav|sliced|ZH|机器识别\n", encoding="utf-8")
        corrected.write_text("a.wav|sliced|ZH|人工校对\n", encoding="utf-8")

        response = self.client.post("/api/training/transcript/skip")

        self.assertEqual(response.status_code, 200, response.text)
        detail = response.json()["message"]
        self.assertIn("备份", detail)
        backups = sorted(asr.glob("sliced_corrected.list.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertIn("人工校对", backups[0].read_text(encoding="utf-8"))
        self.assertIn("机器识别", corrected.read_text(encoding="utf-8"))

    def test_skip_transcript_without_previous_list_creates_no_backup(self) -> None:
        asr = self.root / "custom_data" / "asr"
        asr.mkdir(parents=True, exist_ok=True)
        (asr / "sliced_whisper.list").write_text("a.wav|sliced|ZH|x\n", encoding="utf-8")

        response = self.client.post("/api/training/transcript/skip")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(list(asr.glob("sliced_corrected.list.bak-*")), [])

    def test_reupload_with_same_filename_does_not_overwrite(self) -> None:
        raw = self.root / "custom_data" / "raw"
        with mock.patch.object(training_router, "start_job", return_value="job_slice"):
            first = self.client.post(
                "/api/training/slice",
                files={"recording": ("同期声.wav", b"first-take", "audio/wav")},
            )
            second = self.client.post(
                "/api/training/slice",
                files={"recording": ("同期声.wav", b"second-take", "audio/wav")},
            )

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        first_name = first.json()["filename"]
        second_name = second.json()["filename"]
        self.assertEqual(first_name, "同期声.wav")
        self.assertNotEqual(first_name, second_name)
        self.assertIn("同期声-", second_name)
        self.assertEqual((raw / first_name).read_bytes(), b"first-take")
        self.assertEqual((raw / second_name).read_bytes(), b"second-take")


if __name__ == "__main__":
    unittest.main()
