"""记录页「时长」列的后端契约：合成完成时把产物秒数写进 history 条目。

2026-12 之前 history 条目只有 time/text/params/name/file/download_id，
记录页「时长」列只能硬编码显示「—」。这里钉住新契约：
**成功产出的每一行都带 ``duration``（秒，3 位小数）**，旧条目缺字段由前端显示「—」。

全部 mock 引擎与读回判定：不加载模型、不占 GPU。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.services import core


def _cfg(**overrides):
    base = {
        "gpt_model": "gpt.ckpt",
        "sovits_model": "sovits.pth",
        "ref_audio": "ref.wav",
        "ref_text": "参考。",
        "text_lang": "zh",
        "prompt_lang": "zh",
        "accent_level": "off",
        "auto_lightmid": False,
        "speed": 1.0,
        "temperature": 0.95,
        "top_k": 30,
        "top_p": 0.88,
        "sample_steps": 64,
        "pause_second": 0.15,
        "seed": 20261207,
        "take_selection": True,
    }
    base.update(overrides)
    return base


class HistoryDurationTests(unittest.TestCase):
    def _run(self, seconds: float, text: str = "今天天气真不错。") -> tuple[list[dict], dict]:
        captured: list[dict] = []
        audio = np.full(int(seconds * 32000), 0.05, dtype=np.float32)
        backend = SimpleNamespace(
            ensure=lambda config: None,
            synth_segments=lambda cfg, segments, semantic_token_cb=None: (audio, 32000),
            _inference_calls=SimpleNamespace(count=1),
        )
        judge = SimpleNamespace(cer=lambda audio_path, reference_text: 0.0)
        with TemporaryDirectory() as tmp, patch.object(
            core, "SYNTHESIS_BACKEND", backend
        ), patch.object(core, "READBACK_JUDGE", judge), patch.object(
            core, "append_history", lambda entries: captured.extend(entries)
        ):
            result = core.synthesize_lines(_cfg(), text, output_dir=Path(tmp))
        return captured, result

    def test_history_entry_carries_produced_duration(self) -> None:
        captured, result = self._run(seconds=2.0)
        self.assertEqual(len(captured), 1)
        entry = captured[0]
        self.assertIn("duration", entry)
        assert entry["duration"] is not None
        self.assertAlmostEqual(float(entry["duration"]), 2.0, places=2)
        # 同一条数据先由输出携带，history 只是照抄，二者必须一致。
        self.assertAlmostEqual(
            float(entry["duration"]), float(result["outputs"][0]["duration"]), places=3
        )

    def test_duration_is_stored_even_for_very_short_lines(self) -> None:
        captured, _ = self._run(seconds=0.4, text="嗯。")
        self.assertIn("duration", captured[0])
        self.assertAlmostEqual(float(captured[0]["duration"]), 0.4, places=2)


if __name__ == "__main__":
    unittest.main()
