"""O2（2026-11-30）：default_config 的回落参考音必须校验存在性。

全新安装的数据根没有用户切片（引擎托管仓不含用户数据），回落文件
``custom_data/sliced/训练.wav_…wav`` 必然缺失——此前缺省会带着这个不存在的
路径落定，首次合成必然 ValueError。现在：回落文件不存在则 ref_audio/ref_text
置空（前端走「未设置声音」引导态）；文件存在时行为完全不变。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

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


if __name__ == "__main__":
    unittest.main()
