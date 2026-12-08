"""Disk retention policy.

The rule under test is the conservative one: synthesised run directories older
than the policy allows may go, but never a directory the history or download
registry still points at, never a category folder like ``output/vc``, and never
anything at all unless ``apply=True`` is passed explicitly.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.infra import jsonstore
from backend.services import core, retention


class RetentionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.output = self.root / "output"
        self.output.mkdir()
        patcher = patch.object(core, "OUTPUT_DIR", self.output)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run_dir(self, name: str, *, age_days: float, size: int = 1024) -> Path:
        directory = self.output / name
        directory.mkdir()
        (directory / "001.wav").write_bytes(b"x" * size)
        stamp = time.time() - age_days * 86400
        os.utime(directory, (stamp, stamp))
        return directory

    def test_old_run_directories_are_reported_and_kept_on_dry_run(self) -> None:
        old = self._run_dir("20260101_120000_aaaaaaaa", age_days=40)
        fresh = self._run_dir("20260901_120000_bbbbbbbb", age_days=1)
        with (
            patch.object(core, "load_history_strict", return_value=[]),
            patch.object(core, "load_downloads_strict", return_value={}),
        ):
            plan = retention.scan(max_age_days=30)

        paths = [entry.path for entry in plan.entries]
        self.assertEqual(paths, [str(old)])
        self.assertTrue(fresh.is_dir())
        self.assertGreater(plan.reclaimable_bytes, 0)

    def test_apply_deletes_only_the_planned_directories(self) -> None:
        old = self._run_dir("20260101_120000_aaaaaaaa", age_days=40)
        fresh = self._run_dir("20260901_120000_bbbbbbbb", age_days=1)
        with (
            patch.object(core, "load_history_strict", return_value=[]),
            patch.object(core, "load_downloads_strict", return_value={}),
        ):
            result = retention.prune(max_age_days=30, apply=True)

        self.assertFalse(old.exists())
        self.assertTrue(fresh.is_dir())
        self.assertEqual(result["removed"], 1)
        self.assertGreater(result["freed_bytes"], 0)

    def test_directories_still_referenced_by_history_are_kept(self) -> None:
        old = self._run_dir("20260101_120000_aaaaaaaa", age_days=90)
        kept = old / "001.wav"
        history = [{"file": str(kept)}]
        with (
            patch.object(core, "load_history_strict", return_value=history),
            patch.object(core, "load_downloads_strict", return_value={}),
        ):
            result = retention.prune(max_age_days=1, apply=True)

        self.assertTrue(old.is_dir())
        self.assertEqual(result["removed"], 0)

    def test_directories_still_referenced_by_the_download_registry_are_kept(self) -> None:
        old = self._run_dir("20260101_120000_aaaaaaaa", age_days=90)
        downloads = {"a" * 32: {"path": str(old / "001.wav")}}
        with (
            patch.object(core, "load_history_strict", return_value=[]),
            patch.object(core, "load_downloads_strict", return_value=downloads),
        ):
            result = retention.prune(max_age_days=1, apply=True)

        self.assertTrue(old.is_dir())
        self.assertEqual(result["removed"], 0)

    def test_category_folders_are_never_touched(self) -> None:
        """``output/vc`` belongs to the timbre pipeline, not to synthesis runs."""
        vc = self.output / "vc"
        vc.mkdir()
        (vc / "converted.wav").write_bytes(b"x" * 10)
        stamp = time.time() - 400 * 86400
        os.utime(vc, (stamp, stamp))
        with (
            patch.object(core, "load_history_strict", return_value=[]),
            patch.object(core, "load_downloads_strict", return_value={}),
        ):
            result = retention.prune(max_age_days=1, apply=True)

        self.assertTrue(vc.is_dir())
        self.assertEqual(result["removed"], 0)

    def test_count_cap_evicts_the_oldest_even_when_young(self) -> None:
        dirs = [
            self._run_dir(f"2026010{index}_120000_0000000{index}", age_days=index + 1)
            for index in range(1, 4)
        ]
        with (
            patch.object(core, "load_history_strict", return_value=[]),
            patch.object(core, "load_downloads_strict", return_value={}),
        ):
            plan = retention.scan(max_age_days=365, max_output_dirs=1)

        planned = {entry.path for entry in plan.entries}
        self.assertEqual(planned, {str(dirs[1]), str(dirs[2])})

    def test_missing_output_directory_is_not_an_error(self) -> None:
        with patch.object(core, "OUTPUT_DIR", self.root / "does-not-exist"):
            plan = retention.scan()
        self.assertEqual(plan.entries, [])
        self.assertEqual(plan.reclaimable_bytes, 0)

    def test_policy_is_echoed_back_for_audit(self) -> None:
        with (
            patch.object(core, "load_history_strict", return_value=[]),
            patch.object(core, "load_downloads_strict", return_value={}),
        ):
            result = retention.prune(max_age_days=7, max_output_dirs=3, apply=False)
        self.assertFalse(result["applied"])
        self.assertEqual(result["policy"]["max_age_days"], 7)
        self.assertEqual(result["policy"]["max_output_dirs"], 3)

    def test_apply_aborts_when_reference_lists_cannot_be_read(self) -> None:
        """历史/凭据清单读不到时绝不能删：那和「没有引用」长得一模一样。

        重放审计用例：清理瞬间 history.json 被独占（WinError 32），旧的尽力读
        返回 []，于是所有 30 天以上的输出目录（含台词原文）被当成无主目录删掉。
        """
        old = self._run_dir("20260101_120000_aaaaaaaa", age_days=40)
        unavailable = jsonstore.StoreUnavailableError(
            self.root / "history.json", "[Errno 13] 另一个程序正在使用此文件"
        )
        with patch.object(core, "load_history_strict", side_effect=unavailable):
            plan = retention.scan(max_age_days=30)
            # 只报告不删除：dry run 仍然可用，但会明确标注清单不可靠
            self.assertIn("引用清单", plan.reference_error)
            self.assertEqual([entry.path for entry in plan.entries], [str(old)])
            with self.assertRaises(retention.RetentionUnavailableError) as caught:
                retention.prune(max_age_days=30, apply=True)
        self.assertIn("已中止清理", str(caught.exception))
        self.assertTrue(old.is_dir())
        self.assertTrue((old / "001.wav").is_file())

    def test_apply_aborts_when_download_registry_is_corrupt(self) -> None:
        old = self._run_dir("20260101_120000_aaaaaaaa", age_days=40)
        corrupt = jsonstore.StoreCorruptError(self.root / "downloads.json", None, "bad json")
        with (
            patch.object(core, "load_history_strict", return_value=[]),
            patch.object(core, "load_downloads_strict", side_effect=corrupt),
        ):
            with self.assertRaises(retention.RetentionUnavailableError):
                retention.prune(max_age_days=30, apply=True)
        self.assertTrue(old.is_dir())


class RetentionAbortRouteTests(unittest.TestCase):
    """``POST /api/maintenance/prune?apply=true`` 在清单不可读时必须是 409。"""

    def test_prune_route_returns_409_when_reference_list_unreadable(self) -> None:
        from fastapi.testclient import TestClient

        import backend.app as app_module

        client = TestClient(app_module.create_app())
        unavailable = jsonstore.StoreUnavailableError(
            Path("history.json"), "[Errno 13] 另一个程序正在使用此文件"
        )
        with patch.object(core, "load_history_strict", side_effect=unavailable):
            response = client.post("/api/maintenance/prune", params={"apply": "true"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "RETENTION_REFERENCE_UNAVAILABLE")
        self.assertIn("已中止清理", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
