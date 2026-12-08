"""O2（2026-11-30）：default_config 的回落参考音必须校验存在性。

全新安装的数据根没有用户切片（引擎托管仓不含用户数据），回落文件
``custom_data/sliced/训练.wav_…wav`` 必然缺失——此前缺省会带着这个不存在的
路径落定，首次合成必然 ValueError。现在：回落文件不存在则 ref_audio/ref_text
置空（前端走「未设置声音」引导态）；文件存在时行为完全不变。
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.infra import jsonstore
from backend.services import config_store

FALLBACK_RELATIVE = Path("custom_data") / "sliced" / "训练.wav_0000191040_0000343680.wav"
DEFAULT_REF_TEXT = "这条路走到头，左转就到了。"


class DefaultConfigReferenceFallbackTests(unittest.TestCase):
    def _default_config_with_root(self, root: Path) -> dict:
        with patch.dict(os.environ), patch.object(
            config_store, "resolve_default_environment_root", return_value=str(root)
        ):
            os.environ.pop("REF_AUDIO", None)
            os.environ.pop("REF_TEXT", None)
            return config_store.default_config()

    def test_existing_fallback_reference_is_kept_verbatim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fallback = root / FALLBACK_RELATIVE
            fallback.parent.mkdir(parents=True)
            fallback.write_bytes(b"RIFF")
            cfg = self._default_config_with_root(root)

        self.assertEqual(cfg["ref_audio"], str(fallback))
        self.assertEqual(cfg["ref_text"], DEFAULT_REF_TEXT)

    def test_missing_fallback_reference_is_cleared(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._default_config_with_root(Path(tmp))

        self.assertEqual(cfg["ref_audio"], "")
        self.assertEqual(cfg["ref_text"], "")


class DefaultConfigModelFallbackTests(unittest.TestCase):
    """2026-11-30 审计：显式 env 不得被静默改写成底模。

    引擎在自身 cwd（引擎根）下解析权重，相对路径在这里按后端 cwd 判定不可靠；
    静默回落会让用户以为在用自己的模型，且一旦落盘就回不去。
    """

    def _default_config(self, root: Path) -> dict:
        with patch.object(config_store, "resolve_default_environment_root", return_value=str(root)):
            return config_store.default_config()

    def test_explicit_env_pointing_to_missing_file_is_kept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "not-there.ckpt"
            with patch.dict(os.environ, {"GPT_MODEL": str(missing), "SOVITS_MODEL": str(missing)}):
                cfg = self._default_config(root)

        self.assertEqual(cfg["gpt_model"], str(missing))
        self.assertEqual(cfg["sovits_model"], str(missing))

    def test_explicit_env_pointing_to_existing_file_is_kept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            weights = root / "GPT_weights_v2Pro"
            weights.mkdir(parents=True)
            custom = weights / "mine-e1.ckpt"
            custom.write_bytes(b"w")
            with patch.dict(os.environ, {"GPT_MODEL": str(custom)}):
                cfg = self._default_config(root)

        self.assertEqual(cfg["gpt_model"], str(custom))

    def test_missing_default_paths_fall_back_to_pretrained(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict(os.environ):
                os.environ.pop("GPT_MODEL", None)
                os.environ.pop("SOVITS_MODEL", None)
                cfg = self._default_config(root)

        self.assertEqual(
            cfg["gpt_model"],
            str(root / "GPT_SoVITS" / "pretrained_models" / "s1v3.ckpt"),
        )
        self.assertEqual(
            cfg["sovits_model"],
            str(root / "GPT_SoVITS" / "pretrained_models" / "v2Pro" / "s2Gv2Pro.pth"),
        )


class ConfigUnavailableDegradationTests(unittest.TestCase):
    """瞬时读失败（WinError 32 / WinError 5）不得变成「默认配置覆盖」。

    审计证据（2026-12-01）：杀毒/同步工具短暂独占 config.json 时，旧代码把
    「读不到」当成「没有配置」，界面显示默认值，紧接着的自动保存把默认值整份
    写回，用户设置永久丢失。现在读失败进入降级态：读取回退到上次成功值，
    写入被拒绝（503）。
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "config.json"
        patcher = patch.object(config_store, "CONFIG_FILE", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        config_store._mark_healthy()
        self.addCleanup(config_store._mark_healthy)

    def _user_config(self) -> dict:
        return {
            "top_k": 55,
            "temperature": 0.7,
            "ref_audio": r"D:\voices\mine.wav",
            "ref_text": "这是我自己的参考文本",
            "theme": "dark",
            "schema_version": 1,
        }

    def _locked_config_reads(self):
        """Make reading CONFIG_FILE fail the way a Windows share violation does."""
        original = pathlib.Path.read_text
        target_name = self.path.name

        def failing(self, *args, **kwargs):
            if self.name == target_name:
                raise PermissionError(13, "另一个程序正在使用此文件，进程无法访问。")
            return original(self, *args, **kwargs)

        return patch.object(pathlib.Path, "read_text", failing)

    def test_save_is_refused_and_file_is_untouched_while_locked(self) -> None:
        self.path.write_text(json.dumps(self._user_config(), ensure_ascii=False), encoding="utf-8")
        before = self.path.read_bytes()

        with self._locked_config_reads():
            cfg = config_store.load_config()
            self.assertTrue(config_store.config_read_state()["degraded"])
            with self.assertRaises(config_store.ConfigUnavailableError):
                config_store.save_config({**cfg, "top_k": 56})

        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["top_k"], 55)

    def test_degraded_read_returns_last_good_values_then_recovers(self) -> None:
        saved = config_store.save_config({"top_k": 55, "theme": "dark", "ref_audio": "a.wav"})

        with self._locked_config_reads():
            degraded = config_store.load_config()
        self.assertEqual(degraded["top_k"], saved["top_k"])
        self.assertEqual(degraded["theme"], "dark")
        self.assertEqual(degraded["ref_audio"], "a.wav")
        self.assertTrue(config_store.config_read_state()["degraded"])

        # The lock clears: the next read succeeds and re-enables saving.
        recovered = config_store.load_config()
        self.assertFalse(config_store.config_read_state()["degraded"])
        self.assertEqual(recovered["top_k"], 55)
        config_store.save_config({**recovered, "top_k": 57})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["top_k"], 57)

    def test_missing_file_is_not_a_degraded_state(self) -> None:
        cfg = config_store.load_config()
        self.assertFalse(config_store.config_read_state()["degraded"])
        self.assertEqual(cfg["top_k"], 30)
        config_store.save_config({**cfg, "top_k": 31})
        self.assertTrue(self.path.is_file())

    def test_corrupt_file_still_quarantines_and_stays_writable(self) -> None:
        self.path.write_text("{not json", encoding="utf-8")
        cfg = config_store.load_config()
        self.assertFalse(config_store.config_read_state()["degraded"])
        backups = list(self.dir.glob("config.json.corrupt-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "{not json")
        config_store.save_config({**cfg, "top_k": 32})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["top_k"], 32)


class JsonStoreUnavailableTests(unittest.TestCase):
    """``StoreUnavailableError`` 只覆盖「存在但读不动」，不覆盖「不存在」。"""

    def test_missing_file_returns_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = jsonstore.JsonStore(Path(tmp) / "x.json", default=dict)
            self.assertEqual(store.read(), {})

    def test_locked_file_raises_instead_of_returning_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.json"
            path.write_text('{"keep": 1}', encoding="utf-8")
            store = jsonstore.JsonStore(path, default=dict)
            original = pathlib.Path.read_text

            def failing(self, *args, **kwargs):
                if self.name == path.name:
                    raise PermissionError(13, "locked")
                return original(self, *args, **kwargs)

            with patch.object(pathlib.Path, "read_text", failing):
                with self.assertRaises(jsonstore.StoreUnavailableError):
                    store.read()
                # update() must not fall back to a default payload either: that
                # is how a locked file gets overwritten with defaults.
                with self.assertRaises(jsonstore.StoreUnavailableError):
                    store.update(lambda payload: {**payload, "added": True})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"keep": 1})


class ConfigUnavailableRouteTests(unittest.TestCase):
    """``PUT /api/config`` 在降级态必须 503，而不是把默认值写回去。"""

    def setUp(self) -> None:
        from fastapi.testclient import TestClient

        import backend.app as app_module

        self.client = TestClient(app_module.create_app())
        config_store._mark_healthy()
        self.addCleanup(config_store._mark_healthy)

    def test_put_config_returns_503_instead_of_overwriting(self) -> None:
        saved = config_store.save_config({"top_k": 55, "theme": "dark"})
        config_path = config_store.CONFIG_FILE
        before = config_path.read_bytes()
        reader = pathlib.Path.read_text
        target_name = config_path.name

        def failing(self, *args, **kwargs):
            if self.name == target_name:
                raise PermissionError(13, "另一个程序正在使用此文件，进程无法访问。")
            return reader(self, *args, **kwargs)

        with patch.object(pathlib.Path, "read_text", failing):
            response = self.client.put("/api/config", json={"top_k": 40})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "CONFIG_UNAVAILABLE")
        self.assertIn("已拒绝保存", response.json()["detail"])
        self.assertEqual(config_path.read_bytes(), before)
        self.assertEqual(saved["top_k"], 55)


if __name__ == "__main__":
    unittest.main()
