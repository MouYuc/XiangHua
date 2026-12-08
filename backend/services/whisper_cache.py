"""One resident faster-whisper model per process, shared by every ASR path.

Why this module exists
----------------------

Media ingest and single-audio reference preparation each carried their own
``functools.lru_cache`` loader. A large-v3 float16 model plus its CTranslate2
buffers is roughly 2 GB, and the two caches were populated independently: the
second path to run loaded a *second* copy. On an 8 GB card that pushed the process
close to the limit, and Windows (WDDM) answered by spilling into shared memory, so
inference fell to a crawl. Measured in the 2026-11-01 acceptance run: a 6.8 s clip
sat at "语音转写" for over nine minutes with 98% GPU utilisation and 7.9 GB
resident, while each individual transcription is normally a few seconds.

Sharing one loader means exactly one model is resident, and ``TRANSCRIBE_LOCK``
serialises decoding because the underlying CTranslate2 model is not documented as
safe for concurrent ``transcribe`` calls. The lock is taken while the segment
generator is consumed, not while the HTTP request is handled, so a long analysis
still lets the other path queue behind it instead of deadlocking.

Patching seam: callers keep their own module-level ``_load_whisper`` wrapper, so
existing tests can still patch ``media_analysis._load_whisper`` (the media
ingest facade ``media_ingest`` re-exports it under its historical name).
"""

from __future__ import annotations

import functools
import os
import threading
from pathlib import Path
from typing import Any

# CTranslate2 models are cheap to keep but expensive to duplicate; one slot forces
# a previous language/model to be released before another is loaded.
CACHE_SIZE = 1

# Serialises ``transcribe`` on the shared model (see module docstring).
TRANSCRIBE_LOCK = threading.Lock()

# 内存治理（UX e2e 实测：16GB 机器上后端提交 10GB+，系统 94% → 换页）。
# large-v3 转写模型合成链不需要——只在转写/媒体入库时用，用后空闲一段时间自动
# 卸载（省约 2-3GB RAM/VRAM）。设 XIANGHUA_WHISPER_IDLE_UNLOAD=0 关闭。
IDLE_UNLOAD_SECONDS = float(os.environ.get("XIANGHUA_WHISPER_IDLE_UNLOAD", "300") or 0)

_idle_timer: threading.Timer | None = None
_idle_lock = threading.Lock()


@functools.lru_cache(maxsize=CACHE_SIZE)
def load_whisper(model_name: str):
    """Return the cached ``faster_whisper.WhisperModel`` for ``model_name``.

    本地没有该模型时**拒绝联网兜底**：转写挂在媒体入库/读回请求路径上，隐式
    去 HuggingFace 拉 2.9GB 会把请求卡死（2026-12-01 安装形态审计）。给出可行动
    报错；确需联网下载设 ``XIANGHUA_ALLOW_MODEL_DOWNLOAD=1``。
    """
    _cancel_idle_unload()
    from faster_whisper import WhisperModel

    from scripts.run_whisper import resolve_local_model

    local = resolve_local_model(model_name)
    if local is None and os.environ.get("XIANGHUA_ALLOW_MODEL_DOWNLOAD", "").strip() != "1":
        expected = (
            Path(os.environ.get("XIANGHUA_HOME") or ".") / ".guangpu_webui" / "models" / "models"
        )
        raise RuntimeError(
            f"Whisper 模型（{model_name}）本地未找到（模型库：{expected}）。"
            "请先在引导页下载「Whisper large-v3（转写）」，或设置 "
            "XIANGHUA_ALLOW_MODEL_DOWNLOAD=1 允许联网自动下载。"
        )
    model_ref = str(local) if local is not None else model_name
    try:
        import torch

        device = "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        device = "cpu"
    compute_type = "float16" if device == "cuda" else "int8"
    return WhisperModel(model_ref, device=device, compute_type=compute_type)


def is_loaded() -> bool:
    """模型当前是否驻留（内存治理快照用）。"""
    return load_whisper.cache_info().currsize > 0


def unload_whisper() -> bool:
    """卸载常驻转写模型（内存治理）；返回卸载前是否确有驻留。"""
    _cancel_idle_unload()
    resident = is_loaded()
    if resident:
        load_whisper.cache_clear()
        import gc

        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass
    return resident


def _cancel_idle_unload() -> None:
    global _idle_timer
    with _idle_lock:
        if _idle_timer is not None:
            _idle_timer.cancel()
            _idle_timer = None


def _arm_idle_unload() -> None:
    """转写完成后挂定时器：空闲超时自动卸载（期间任何 load 都会取消）。"""
    if IDLE_UNLOAD_SECONDS <= 0:
        return
    global _idle_timer
    with _idle_lock:
        if _idle_timer is not None:
            _idle_timer.cancel()
        _idle_timer = threading.Timer(IDLE_UNLOAD_SECONDS, unload_whisper)
        _idle_timer.daemon = True
        _idle_timer.start()


def transcribe(
    path: str | Path,
    *,
    model: str = "large-v3",
    language: str | None = "zh",
    beam_size: int = 1,
    vad_filter: bool = False,
    loader: Any | None = None,
) -> tuple[str, Any]:
    """Transcribe one file and return ``(text, info)``.

    ``loader`` lets a caller keep its own patchable ``_load_whisper`` seam; when it
    is omitted the shared cache is used.
    """
    whisper = (loader or load_whisper)(model)
    with TRANSCRIBE_LOCK:
        segments, info = whisper.transcribe(
            str(path),
            beam_size=beam_size,
            vad_filter=vad_filter,
            language=language,
        )
        # Consumed inside the lock on purpose: the generator drives the model.
        text = "".join(segment.text for segment in segments)
    _arm_idle_unload()
    return text, info
