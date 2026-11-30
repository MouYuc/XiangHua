"""Repository-wide path and limit constants.

Extracted verbatim from ``backend.services.core`` so leaf services can read the
repository layout without importing the synthesis facade. ``core`` keeps
re-exporting every name unchanged, so ``core.CONFIG_DIR`` and the
``patch.object(core, "CONFIG_DIR")`` test seam behave exactly as before.

Only pure constants live here. Anything with side effects (locks, stores) or
that belongs to the domain (``SUPPORTED_SYNTHESIS_LANGUAGES``, which is defined
in :mod:`backend.domain.text`) stays where it is.
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: 数据根（A1，2026-11-23）：``XIANGHUA_HOME`` 指向可写数据区（.guangpu_webui/output/
#: 引擎与用户资产的默认落点）。壳与安装器在拉起 Python 前设置该环境变量；
#: 未设置时数据根 = REPO_ROOT，仓库/开发形态行为与历史完全一致。
#: 注意：常量在 import 时绑定——打包形态下环境变量必须先于解释器就位（launcher.cs 负责）。
def _data_home() -> Path:
    raw = (os.environ.get("XIANGHUA_HOME") or "").strip()
    if not raw:
        return REPO_ROOT
    return Path(raw).expanduser()

DATA_HOME = _data_home()

CONFIG_DIR = DATA_HOME / ".guangpu_webui"
CONFIG_FILE = CONFIG_DIR / "config.json"
HISTORY_FILE = CONFIG_DIR / "history.json"
OUTPUT_DIR = DATA_HOME / "output"
REFERENCE_AUDIO_DIR = CONFIG_DIR / "reference_audio"
#: 训练状态/日志/产物索引（原 training.py 本地常量收编，随数据根走）。
TRAIN_STATE_FILE = CONFIG_DIR / "train_state.json"
TRAIN_LOGS_DIR = CONFIG_DIR / "train_logs"
TRAIN_RUNS_DIR = CONFIG_DIR / "train_runs"
TRAIN_CHECKPOINT_FILE = CONFIG_DIR / "train_checkpoints.json"
REFERENCE_AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}
MAX_REFERENCE_AUDIO_BYTES = 100 * 1024 * 1024
MAX_PATCH_BYTES = 1024 * 1024
ORB_COLOR_DEFAULTS = {
    "orb_synthesis_token_color": "#75BBFF",
    "orb_settled_color": "#69DDA4",
    "orb_playback_token_color": "#F8FBFF",
}
TRAINING_AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}
DOWNLOADABLE_SUFFIXES = TRAINING_AUDIO_SUFFIXES | {".zip", ".srt"}
#: On-disk format version for ``config.json``. Bump it and add a migration entry
#: in the config store whenever a persisted field changes meaning.
CONFIG_SCHEMA_VERSION = 1
#: How many synthesis history rows are kept. Older rows are dropped on write —
#: this is a bounded activity log, not an audit trail (provenance sidecars are
#: the durable record).
HISTORY_LIMIT = 200
#: The download registry is a credential map for ``/api/files/<id>``. Entries
#: whose backing file is gone are pruned on write so the map cannot grow forever.
DOWNLOADS_LIMIT = 5000
#: Hard ceiling for a single ffmpeg remux. Generous for a 10-minute take,
#: short enough that a wedged process cannot hold the GPU lease for the session.
FFMPEG_TIMEOUT_SECONDS = 120
