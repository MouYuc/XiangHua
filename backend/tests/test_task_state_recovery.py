"""Recovery, cancellation and persistence guarantees of the task-state layer.

Each test class here owns one process-wide concern:

* ``TrainingStateRecoveryTests`` — a ``train_state.json`` left ``running`` by a dead
  backend must be recovered instead of pinning the training page forever.
* ``TrainingStatePersistenceTests`` — ``train_state.json`` / ``train_checkpoints.json``
  writes are locked and atomic, and a corrupt file is never replaced with defaults.
* ``TrainingCancelSemanticsTests`` — stopping a job that has no live child process
  (waiting for the GPU lease, or between commands) still cancels it and records
  ``cancelled`` instead of ``fail``.
* ``TrainingProgressTests`` — the prepare steps report a staircase instead of 0%.
* ``MediaInterruptionRecoveryTests`` — sessions stuck in ``uploading``/``running`` after
  a restart are failed and become analysable again.
* ``MediaSessionSummaryCacheTests`` — ``list_sessions`` stays cheap without going stale.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from unittest import mock

from backend.services import media_sessions, training
from backend.services.media_sessions import MediaSessionStore


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class _IsolatedTrainingState(unittest.TestCase):
    """Point every training-state path at a private temp directory."""

    def setUp(self) -> None:
        import tempfile
        from pathlib import Path

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.state_file = root / "train_state.json"
        self.state_dir = root
        for name, value in (
            ("TRAIN_STATE_FILE", self.state_file),
            ("TRAIN_CHECKPOINT_FILE", root / "train_checkpoints.json"),
            ("TRAIN_LOGS_DIR", root / "train_logs"),
            ("TRAIN_RUNS_DIR", root / "train_runs"),
        ):
            patcher = mock.patch.object(training, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Memory governance unloads/reloads the real engine; irrelevant here and it
        # would make every job test import torch.
        governor = mock.Mock(prepare_for_training=mock.Mock(return_value={}),
                             restore_after_training=mock.Mock(return_value={}))
        patcher = mock.patch.object(training, "memory_governor", governor)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.job_ids: list[str] = []

    def write_state(self, payload: dict) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def state_with(self, **statuses: str) -> dict:
        state = training.default_state()
        for step, status in statuses.items():
            state["steps"][step]["status"] = status
            state["steps"][step]["started"] = "2026-12-01 10:00:00"
        return state

    def start_job(self, *args, **kwargs) -> str:
        job_id = training.start_job(*args, **kwargs)
        self.job_ids.append(job_id)
        return job_id

    def wait_job(self, job_id: str, timeout: float = 15.0) -> None:
        job = training._JOBS.get(job_id) or {}
        thread = job.get("thread")
        if thread is not None:
            thread.join(timeout)

    def tearDown(self) -> None:
        with training._JOBS_LOCK:
            for job_id in self.job_ids:
                training._JOBS.pop(job_id, None)
        super().tearDown()


class TrainingStateRecoveryTests(_IsolatedTrainingState):
    def test_stale_running_step_is_marked_failed(self) -> None:
        self.write_state(self.state_with(train="running", feat="running"))

        with mock.patch.object(training, "running_jobs", return_value=[]):
            recovered = training.recover_interrupted_steps()

        self.assertEqual(recovered, 2)
        steps = training.load_state()["steps"]
        self.assertEqual(steps["train"]["status"], training.ST_FAIL)
        self.assertIn("服务重启", steps["train"]["note"])
        self.assertTrue(steps["train"]["ended"])
        self.assertEqual(steps["feat"]["status"], training.ST_FAIL)
        # Untouched steps must stay pending — recovery is not "mark everything done".
        self.assertEqual(steps["asr"]["status"], training.ST_PENDING)

    def test_live_job_is_not_recovered(self) -> None:
        self.write_state(self.state_with(train="running"))

        with mock.patch.object(
            training,
            "running_jobs",
            return_value=[{"job_id": "train_1", "step": "train", "title": "模型训练", "log": ""}],
        ):
            recovered = training.recover_interrupted_steps()

        self.assertEqual(recovered, 0)
        self.assertEqual(training.load_state()["steps"]["train"]["status"], training.ST_RUNNING)

    def test_missing_state_file_stays_missing(self) -> None:
        with mock.patch.object(training, "running_jobs", return_value=[]):
            self.assertEqual(training.recover_interrupted_steps(), 0)
        self.assertFalse(self.state_file.exists(), "recovery must not invent a state file")

    def test_recovered_state_is_listed_as_failed_not_running(self) -> None:
        """The task centre must stop showing a phantom 进行中 training job."""
        from backend.services import job_registry_training

        self.write_state(self.state_with(train="running"))
        with mock.patch.object(training, "running_jobs", return_value=[]):
            training.recover_interrupted_steps()

        records = job_registry_training.collect_training(None)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "failed")
        self.assertFalse(records[0]["cancelable"])
        self.assertIn("服务重启", records[0]["error"])


class TrainingStatePersistenceTests(_IsolatedTrainingState):
    def test_corrupt_state_is_not_overwritten_with_defaults(self) -> None:
        truncated = '{"steps": {"train": {"status": "run'
        self.state_file.write_text(truncated, encoding="utf-8")

        training.mark_step("correct", training.ST_DONE, note="人工校对")

        # The store quarantines the unreadable file instead of replacing it with a
        # default payload (which is how "训练全部归零" used to happen).
        self.assertFalse(self.state_file.exists())
        backups = list(self.state_dir.glob("train_state.json.corrupt-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), truncated)
        # Readers still get a usable (default) view instead of raising.
        self.assertEqual(training.load_state()["steps"]["train"]["status"], training.ST_PENDING)

    def test_save_state_writes_atomically_without_temp_leftovers(self) -> None:
        state = training.default_state()
        state["steps"]["train"]["status"] = training.ST_DONE
        training.save_state(state)

        self.assertEqual(
            json.loads(self.state_file.read_text(encoding="utf-8"))["steps"]["train"]["status"],
            training.ST_DONE,
        )
        self.assertEqual(list(self.state_dir.glob("train_state.json.*.tmp")), [])

    def test_concurrent_step_updates_do_not_lose_each_other(self) -> None:
        self.write_state(self.state_with())

        def worker(step: str) -> None:
            for index in range(10):
                training.mark_step(step, training.ST_DONE, note=f"{step}-{index}")

        threads = [
            threading.Thread(target=worker, args=(step,)) for step in ("slice", "asr", "feat")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)

        steps = training.load_state()["steps"]
        for step in ("slice", "asr", "feat"):
            self.assertEqual(steps[step]["status"], training.ST_DONE, step)
            self.assertEqual(steps[step]["note"], f"{step}-9", step)

    def test_corrupt_checkpoint_file_is_preserved(self) -> None:
        from backend.services import training as train_backend

        path = train_backend.TRAIN_CHECKPOINT_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")

        training.save_checkpoint_entries("train_1", {"stage": "s1"})

        self.assertEqual(path.read_text(encoding="utf-8"), "{not json")
        self.assertEqual(training.list_checkpoint_entries(), [])


class TrainingCancelSemanticsTests(_IsolatedTrainingState):
    def test_cancel_without_live_process_is_accepted_and_recorded(self) -> None:
        """Waiting for the GPU lease means "no child process yet" — not "not cancellable"."""
        gate = threading.Event()
        job_id = self.start_job("feat", "特征提取", [], pre=lambda: gate.wait(10))

        try:
            self.assertTrue(_wait_until(lambda: job_id in training._JOBS))
            # The worker is inside its first preparation call: thread alive, no proc.
            self.assertTrue(training.stop_job(job_id))
            # The UI must see 已取消 immediately, not 进行中 until the card frees.
            self.assertEqual(training.load_state()["steps"]["feat"]["status"], training.ST_CANCELLED)
        finally:
            gate.set()
            self.wait_job(job_id)

        steps = training.load_state()["steps"]
        self.assertEqual(steps["feat"]["status"], training.ST_CANCELLED)
        self.assertIn("取消", steps["feat"]["note"])

    def test_finished_job_is_not_cancellable(self) -> None:
        job_id = self.start_job("feat", "特征提取", [])
        self.wait_job(job_id)
        self.assertFalse(training.stop_job(job_id))

    def test_cancelled_step_is_reported_as_cancelled_by_the_registry(self) -> None:
        from backend.services import job_registry_training

        self.write_state(self.state_with(correct="cancelled"))
        records = job_registry_training.collect_training(None)
        record = next(row for row in records if row["title"] == "人工校对")
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], "")
        self.assertFalse(record["cancelable"])


class TrainingProgressTests(_IsolatedTrainingState):
    def test_progress_floor_only_moves_forward(self) -> None:
        training._raise_progress_floor("feat", 25.0)
        self.assertEqual(
            training.load_state()["steps"]["feat"]["progress"]["overall_percent"], 25.0
        )
        # A later, smaller value must never make the bar go backwards.
        training._raise_progress_floor("feat", 10.0)
        self.assertEqual(
            training.load_state()["steps"]["feat"]["progress"]["overall_percent"], 25.0
        )
        training._raise_progress_floor("feat", 75.0)
        self.assertEqual(
            training.load_state()["steps"]["feat"]["progress"]["overall_percent"], 75.0
        )

    def test_prepare_step_reports_real_progress_while_running(self) -> None:
        python = sys.executable
        cmds = [([python, "-c", "pass"], str(self.state_dir), None) for _ in range(4)]
        job_id = self.start_job("feat", "特征提取", cmds)
        self.wait_job(job_id)

        step = training.load_state()["steps"]["feat"]
        self.assertEqual(step["status"], training.ST_DONE)
        # Four finished sub-commands = all four staircase steps, never 0%.
        self.assertGreaterEqual(step["progress"]["overall_percent"], 100.0)


class MediaInterruptionRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile
        from pathlib import Path

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.store = MediaSessionStore(self.root)
        self.active: list[str] = []
        self.addCleanup(self._forget_active)

    def _forget_active(self) -> None:
        from backend.services.media_analysis import _ACTIVE_ANALYSES

        for session_id in self.active:
            _ACTIVE_ANALYSES.pop(session_id, None)

    def make_session(self, status: str, *, with_source: bool) -> str:
        session = self.store.create_session(f"会话-{status}", rights_declared=True)
        session_id = session["session_id"]
        if with_source:
            session["source"] = {"analysis_audio": "a.wav", "export_audio": "b.wav"}
        session["job"] = {
            "status": status,
            "stage": "转码中" if status == "uploading" else "说话人分离 40%",
            "progress": 0.4,
            "message": "",
            "error": "",
        }
        self.store.save(session)
        return session_id

    def test_interrupted_upload_is_failed(self) -> None:
        session_id = self.make_session("uploading", with_source=False)

        self.assertEqual(self.store.recover_interrupted_sessions(), 1)

        job = self.store.load(session_id)["job"]
        self.assertEqual(job["status"], "fail")
        self.assertIn("重新上传", job["error"])

    def test_interrupted_analysis_without_live_thread_is_failed(self) -> None:
        session_id = self.make_session("running", with_source=True)

        self.assertEqual(self.store.recover_interrupted_sessions(), 1)
        self.assertEqual(self.store.load(session_id)["job"]["status"], "fail")

    def test_live_analysis_is_never_touched(self) -> None:
        from backend.services.media_analysis import _ACTIVE_ANALYSES

        session_id = self.make_session("running", with_source=True)
        _ACTIVE_ANALYSES[session_id] = "token"
        self.active.append(session_id)

        self.assertEqual(self.store.recover_interrupted_sessions(), 0)
        self.assertEqual(self.store.load(session_id)["job"]["status"], "running")

    def test_finished_sessions_are_untouched(self) -> None:
        done_id = self.make_session("done", with_source=True)
        fail_id = self.make_session("fail", with_source=True)

        self.assertEqual(self.store.recover_interrupted_sessions(), 0)
        self.assertEqual(self.store.load(done_id)["job"]["status"], "done")
        self.assertEqual(self.store.load(fail_id)["job"]["status"], "fail")

    def test_stale_running_state_no_longer_blocks_reanalysis(self) -> None:
        """A restart-interrupted analysis used to answer 「已经在分析中」 forever."""
        from backend.services.media_ingest import MediaIngestService

        session_id = self.make_session("running", with_source=True)
        service = MediaIngestService(self.root)

        with mock.patch.object(service, "_run_analysis", lambda *a, **kw: None):
            started = service.start_analysis(session_id)
            self.assertEqual(started["job"]["status"], "running")
            # Second call while the (fake) worker is registered must still refuse.
            with self.assertRaises(media_sessions.MediaIngestError):
                service.start_analysis(session_id)

        from backend.services.media_analysis import _ACTIVE_ANALYSES

        _ACTIVE_ANALYSES.pop(session_id, None)


class MediaSessionSummaryCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile
        from pathlib import Path

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.store = MediaSessionStore(self.root)
        media_sessions._SUMMARY_CACHE.clear()
        self.addCleanup(media_sessions._SUMMARY_CACHE.clear)

    def test_summary_shape_is_unchanged(self) -> None:
        self.store.create_session("第3集", rights_declared=True)
        row = self.store.list_sessions()[0]
        self.assertEqual(
            set(row),
            {
                "session_id",
                "name",
                "created_at",
                "updated_at",
                "language",
                "source",
                "job",
                "speaker_count",
                "segment_count",
                "selected_speaker",
                "dataset",
            },
        )

    def test_cache_is_used_and_invalidated_by_a_write(self) -> None:
        session = self.store.create_session("第3集", rights_declared=True)
        self.assertEqual(self.store.list_sessions()[0]["name"], "第3集")

        class _NoJsonLoads:
            JSONDecodeError = json.JSONDecodeError

            @staticmethod
            def loads(*_args, **_kwargs):
                raise AssertionError("cache miss: session.json was parsed again")

        # Same file, unchanged mtime/size → served from the summary cache.
        with mock.patch.object(media_sessions, "json", _NoJsonLoads):
            self.assertEqual(self.store.list_sessions()[0]["name"], "第3集")

        self.store.patch(session["session_id"], lambda fresh: {**fresh, "name": "第3集重命名"})
        self.assertEqual(self.store.list_sessions()[0]["name"], "第3集重命名")

    def test_many_segments_do_not_change_the_summary(self) -> None:
        session = self.store.create_session("长片", rights_declared=True)
        session["segments"] = [{"segment_id": f"seg_{index:04d}"} for index in range(500)]
        session["speakers"] = [{"speaker_id": "spk_01"}, {"speaker_id": "spk_02"}]
        self.store.save(session)

        row = self.store.list_sessions()[0]
        self.assertEqual(row["segment_count"], 500)
        self.assertEqual(row["speaker_count"], 2)


if __name__ == "__main__":
    unittest.main()
