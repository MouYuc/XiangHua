"""Config persistence: defaults, overlay read and atomic merged write.

Extracted verbatim from ``backend.services.core`` (2026-11, third wave) so the
facade converges into pure re-exports. ``core`` re-exports ``default_config``/
``load_config``/``save_config`` unchanged, so ``core.load_config()`` call sites
and ``patch.object(core, "load_config")`` test seams keep working; this module
must never import ``core`` (that would rebuild the facade cycle).
"""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any

from backend.domain.pronunciation import AccentLevel
from backend.domain.text import SUPPORTED_SYNTHESIS_LANGUAGES
from backend.infra import jsonstore
from backend.infra.gptsovits_env import resolve_default_environment_root
from backend.infra.logging import get_logger
from backend.infra.paths import (
    CONFIG_FILE,
    CONFIG_SCHEMA_VERSION,
    ORB_COLOR_DEFAULTS,
    REPO_ROOT,
)

# Same logger namespace as the facade these functions were extracted from, so
# structured-log output is byte-identical with pre-refactor runs.
logger = get_logger("xianghua.core")


class ConfigUnavailableError(RuntimeError):
    """The configuration file exists but cannot be read right now.

    Raised by :func:`save_config` while the module is in the degraded state, so
    a caller never rewrites ``config.json`` from values it could not load —
    that is exactly the path that used to erase a user's settings after a
    transient Windows share violation on the file.
    """

    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__("配置文件暂时读不到，已拒绝保存以免覆盖用户配置。")


#: Degraded-state bookkeeping. ``detail`` is non-empty while the last read of
#: ``config.json`` failed with an OS-level error; ``snapshot`` is the last
#: payload we successfully read/wrote, so a degraded read still returns the
#: user's effective settings instead of "everything is default".
_STATE_LOCK = threading.RLock()
_STATE: dict[str, Any] = {"detail": "", "snapshot": None}


def config_read_state() -> dict[str, Any]:
    """Whether ``config.json`` is currently unreadable, and why.

    Read-only probe for diagnostics (``/api/environment`` and the UI can show
    "配置文件暂时不可读" instead of pretending the defaults are the truth).
    """
    with _STATE_LOCK:
        return {"degraded": bool(_STATE["detail"]), "detail": str(_STATE["detail"])}


def _mark_degraded(detail: str) -> None:
    with _STATE_LOCK:
        _STATE["detail"] = str(detail or "配置文件暂时不可读")


def _mark_healthy(payload: dict[str, Any] | None = None) -> None:
    with _STATE_LOCK:
        _STATE["detail"] = ""
        if payload is not None:
            _STATE["snapshot"] = dict(payload)


def _degraded_snapshot() -> dict[str, Any] | None:
    with _STATE_LOCK:
        snapshot = _STATE["snapshot"]
    return dict(snapshot) if isinstance(snapshot, dict) else None


def default_config() -> dict[str, Any]:
    root = resolve_default_environment_root(REPO_ROOT)

    def path(*parts: str) -> str:
        return str(Path(root, *parts))

    def _model_path(env_name: str, default_parts: tuple[str, ...], fallback_parts: tuple[str, ...]) -> str:
        """模型权重默认值：**显式 env 永远优先且不被静默改写**。

        env 指向的文件不存在时保留原值并告警——引擎是在自身 cwd（引擎根）下加载
        权重的（`backend/engine/tts.py:backend_cwd`），相对路径在这里按后端 cwd
        判定本就不可靠；静默换成官方底模会让用户以为在用自己的模型，且一旦
        `save_config` 把合并结果写盘就再也回不去了。只有**未显式设置**的默认路径
        缺失（全新数据根）才回落官方底模——零样本开箱可用。
        """
        explicit = os.environ.get(env_name)
        if explicit:
            if not Path(explicit).expanduser().is_file():
                logger.warning(
                    "%s 指向的文件不存在（%s），按原值保留；如需回落官方底模请手动清空该设置。",
                    env_name,
                    explicit,
                )
            return explicit
        default = path(*default_parts)
        if Path(default).expanduser().is_file():
            return default
        return path(*fallback_parts)

    gpt_model = _model_path(
        "GPT_MODEL",
        ("GPT_weights_v2Pro", "guangpu07-e14.ckpt"),
        ("GPT_SoVITS", "pretrained_models", "s1v3.ckpt"),
    )
    sovits_model = _model_path(
        "SOVITS_MODEL",
        ("SoVITS_weights_v2Pro", "guangpu07_e12_s396.pth"),
        ("GPT_SoVITS", "pretrained_models", "v2Pro", "s2Gv2Pro.pth"),
    )
    # O2（2026-11-30）：回落参考音必须校验存在性。全新安装的数据根没有用户的
    # 切片（引擎托管仓不含用户数据），回落文件必然缺失，首次合成必然
    # ValueError——置空 ref_audio/ref_text，前端走「未设置声音」引导态。
    # 显式 REF_AUDIO 与模型两项同规则：原值保留、不做存在性改写。
    ref_audio = os.environ.get("REF_AUDIO") or path("custom_data", "sliced", "训练.wav_0000191040_0000343680.wav")
    ref_text = os.environ.get("REF_TEXT", "这条路走到头，左转就到了。")
    if not os.environ.get("REF_AUDIO") and not Path(ref_audio).expanduser().is_file():
        ref_audio = ""
        ref_text = ""
    return {
        "gpt_sovits_root": root,
        "gpt_model": gpt_model,
        "sovits_model": sovits_model,
        "ref_audio": ref_audio,
        "ref_text": ref_text,
        "text_lang": "zh",
        "prompt_lang": "zh",
        "top_k": int(os.environ.get("TOP_K", "30")),
        "top_p": float(os.environ.get("TOP_P", "0.88")),
        "temperature": float(os.environ.get("TEMPERATURE", "0.95")),
        "sample_steps": int(os.environ.get("SAMPLE_STEPS", "64")),
        "speed": float(os.environ.get("SPEED", "1.0")),
        "pause_second": float(os.environ.get("PAUSE_SECOND", "0.15")),
        "voice_profile_id": os.environ.get("VOICE_PROFILE_ID", "current"),
        "accent_id": os.environ.get("ACCENT_ID", "standard"),
        "accent_level": os.environ.get("ACCENT_LEVEL", "off"),
        "take_selection": os.environ.get("TAKE_SELECTION", "1") != "0",
        "mixed_eos_floor": None,
        "mixed_token_cap": None,
        "auto_lightmid": os.environ.get("AUTO_LIGHTMID", "0") == "1",
        "theme": os.environ.get("GP_THEME", "auto"),
        **ORB_COLOR_DEFAULTS,
    }


def _config_store() -> jsonstore.JsonStore:
    """Store bound to the *current* ``CONFIG_FILE``.

    Built per call (and not cached) on purpose: tests and the environment
    picker repoint ``CONFIG_FILE``/``CONFIG_DIR`` at runtime (previously on
    ``core``, now on this module), and the ``JsonStore`` lock registry is keyed
    by path, so a fresh instance still shares the same lock as every other
    writer of that file.
    """
    return jsonstore.JsonStore(
        CONFIG_FILE,
        default=default_config,
        schema_version=CONFIG_SCHEMA_VERSION,
        validate=lambda payload: isinstance(payload, dict),
    )


def load_config() -> dict[str, Any]:
    """Effective configuration: defaults overlaid with ``config.json``.

    A corrupt file is *preserved* by the store (``config.json.corrupt-<ts>``)
    and reported on stderr instead of being silently replaced, so a user whose
    settings vanish can still recover them.

    A file that merely cannot be *read* right now (locked by another process,
    ACL-denied) puts this module into the degraded state: the last successfully
    read payload is returned when we have one, and :func:`save_config` refuses
    to write until a read succeeds again.
    """
    cfg = default_config()
    try:
        stored = _config_store().read()
    except jsonstore.StoreUnavailableError as exc:
        _mark_degraded(str(exc.detail))
        logger.error(
            "配置文件暂时读不到，进入降级态（读取回退到上次成功值，写入将被拒绝）：%s", exc
        )
        snapshot = _degraded_snapshot()
        if snapshot is not None:
            cfg.update({key: value for key, value in snapshot.items() if key != "schema_version"})
        return _finalize_config(cfg)
    except jsonstore.StoreCorruptError as exc:
        logger.error("%s 读取失败，已按默认配置启动：%s", exc.path.name, exc)
        return _finalize_config(cfg)
    if isinstance(stored, dict):
        # ``schema_version`` is bookkeeping, not user configuration.
        cfg.update({key: value for key, value in stored.items() if key != "schema_version"})
    _mark_healthy(cfg)
    return _finalize_config(cfg)


def _finalize_config(cfg: dict[str, Any]) -> dict[str, Any]:
    for field in ("text_lang", "prompt_lang"):
        if cfg.get(field) not in SUPPORTED_SYNTHESIS_LANGUAGES:
            cfg[field] = "zh"
    for field, default in ORB_COLOR_DEFAULTS.items():
        value = str(cfg.get(field) or "").upper()
        cfg[field] = value if re.fullmatch(r"#[0-9A-F]{6}", value) else default
    if cfg.get("theme") not in {"auto", "light-green", "light-blue", "dark", "nymbo"}:
        cfg["theme"] = "auto"
    if cfg.get("accent_level") not in {level.value for level in AccentLevel}:
        cfg["accent_level"] = "off"
    return cfg


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Merge ``cfg`` over the defaults and persist atomically.

    Refuses to write while the file is in the degraded state (see
    :func:`load_config`): the payload the caller merged was built from a
    fallback, so writing it would replace a file we simply could not read.
    """
    with _STATE_LOCK:
        degraded_detail = str(_STATE["detail"])
    if degraded_detail:
        logger.error("拒绝保存配置文件：当前处于降级态（%s）。", degraded_detail)
        raise ConfigUnavailableError(degraded_detail)
    merged = default_config()
    merged.update(cfg)
    _config_store().write(merged)
    _mark_healthy(merged)
    return merged
