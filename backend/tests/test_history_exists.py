"""历史条目音频存在性（exists 加法字段）。

背景：``output/`` 会被保留策略清理/裁剪，但历史记录只是活动日志——
``GET /api/history`` 在读出时逐条实时 stat 音频文件并附加 ``exists``，
前端据此跳过 ``<audio>`` 渲染，避免一次导航产生几十条 404。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from fastapi.testclient import TestClient

import backend.app as app_module
from backend.services import history_store


class HistoryExistsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config_dir = Path(self._tmp.name) / ".guangpu_webui"
        self.history_file = self.config_dir / "history.json"
        patchers = (
            mock.patch.object(history_store, "CONFIG_DIR", self.config_dir),
            mock.patch.object(history_store, "HISTORY_FILE", self.history_file),
        )
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    # ------------------------------------------------------------------ utils

    def _seed(self, entries: list[dict]) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.history_file.write_text(
            json.dumps(entries, ensure_ascii=False), encoding="utf-8"
        )

    def _write_wav(self, name: str = "001.wav") -> Path:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        path = self.config_dir / name
        path.write_bytes(b"RIFF")  # 只测存在性，不需要真实音频字节
        return path

    # ------------------------------------------------------------------ tests

    def test_existing_file_reports_exists_true(self) -> None:
        wav = self._write_wav()
        self._seed(
            [
                {"time": "11-30 10:00", "text": "你好", "file": str(wav),
                 "download_id": "a" * 32},
            ]
        )
        loaded = history_store.load_history_with_downloads()
        self.assertTrue(loaded[0]["exists"])

    def test_deleted_file_reports_exists_false_and_api_survives(self) -> None:
        wav = self._write_wav()
        self._seed(
            [
                {"time": "11-30 10:00", "text": "你好", "file": str(wav),
                 "download_id": "a" * 32},
            ]
        )
        wav.unlink()  # 模拟 output 清理：文件被删、历史照旧
        client = TestClient(app_module.create_app())
        response = client.get("/api/history")
        self.assertEqual(response.status_code, 200)
        entry = response.json()[0]
        self.assertFalse(entry["exists"])
        # 记录文案仍保留展示，不因文件消失被删除。
        self.assertEqual(entry["text"], "你好")
        # file 字段照旧被路由隐藏，url 照旧由凭据派生。
        self.assertNotIn("file", entry)

    def test_exists_field_is_additive_and_not_persisted(self) -> None:
        wav = self._write_wav()
        self._seed(
            [
                {"time": "11-30 10:00", "text": "你好", "file": str(wav),
                 "download_id": "b" * 32},
            ]
        )
        history_store.load_history_with_downloads()
        # exists 是读出时的实时标记，绝不写回 history.json。
        on_disk = json.loads(self.history_file.read_text(encoding="utf-8"))
        self.assertNotIn("exists", on_disk[0])
        # 既有字段不受影响（加法字段不改变旧断言）。
        self.assertEqual(on_disk[0]["download_id"], "b" * 32)
        self.assertEqual(on_disk[0]["text"], "你好")

    def test_legacy_entry_without_download_id_falls_back_to_file_stat(self) -> None:
        wav = self._write_wav()
        self._seed([{"time": "11-30 10:00", "text": "旧条目", "file": str(wav)}])
        loaded = history_store.load_history_with_downloads()
        self.assertTrue(loaded[0]["exists"])

    def test_broken_credential_but_file_present_reports_exists_true(self) -> None:
        wav = self._write_wav()
        self._seed(
            [
                {"time": "11-30 10:00", "text": "你好", "file": str(wav),
                 "download_id": "c" * 32},
            ]
        )
        # 凭据注册表为空 → resolve_download 失败，回退 stat 原始 file 字段。
        loaded = history_store.load_history_with_downloads()
        self.assertTrue(loaded[0]["exists"])

    def test_empty_file_field_reports_exists_false(self) -> None:
        self._seed([{"time": "11-30 10:00", "text": "失败行", "file": "",
                     "download_id": ""}])
        loaded = history_store.load_history_with_downloads()
        self.assertFalse(loaded[0]["exists"])

    def test_whole_output_dir_gone_never_500(self) -> None:
        # 整个 output 子目录消失：stat 抛 FileNotFoundError，必须兜底 False。
        self._seed(
            [
                {"time": "11-30 10:00", "text": "你好", "file": "Z:/no/such/dir/1.wav",
                 "download_id": "d" * 32},
            ]
        )
        loaded = history_store.load_history_with_downloads()
        self.assertFalse(loaded[0]["exists"])

    def test_downloads_map_is_read_once_per_request(self) -> None:
        """2026-11-30 审计：N 条带凭据条目此前各自 resolve_download → N 次重读
        downloads.json（本机 85 条实测 ~94ms）。现在整个请求只读一次。"""
        entries = []
        for index in range(5):
            wav = self._write_wav(f"{index:03d}.wav")
            entries.append(
                {"time": "11-30 10:00", "text": "你好", "file": str(wav),
                 "download_id": f"{index:032x}"}
            )
        self._seed(entries)
        with mock.patch.object(
            history_store, "_load_downloads", wraps=history_store._load_downloads
        ) as loader:
            loaded = history_store.load_history_with_downloads()

        self.assertEqual(loader.call_count, 1)
        self.assertTrue(all(entry["exists"] for entry in loaded))

    def test_directory_in_file_field_is_not_exists(self) -> None:
        """目录不会被当成可播放音频（exists=true 会让 /api/files 仍失败）。"""
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self._seed([{"time": "11-30 10:00", "text": "目录", "file": str(self.config_dir)}])
        loaded = history_store.load_history_with_downloads()
        self.assertFalse(loaded[0]["exists"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
