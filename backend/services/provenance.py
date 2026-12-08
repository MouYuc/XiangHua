"""C2PA-style provenance sidecars for synthesised audio.

Every output file gets a sibling ``<stem>.provenance.json`` manifest that
records what was generated, from which voice card, under which license and
consent, plus an HMAC-SHA256 signature made with the server key. The sidecar
is deliberately best-effort: a provenance failure must never break or slow
the synthesis path (``write_provenance`` swallows card-lookup errors and
leaves ``license_id``/``consent_id`` as ``None`` when the card is missing).

The server key lives at ``CONFIG_DIR/provenance.key`` as 64 hex characters
(32 bytes). It is created on first use; tests may patch
``PROVENANCE_KEY_FILE`` or pass ``key_path`` to keep the real config dir
untouched.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.infra.logging import get_logger
from backend.infra.paths import CONFIG_DIR

logger = get_logger("xianghua.provenance")

PROVENANCE_SCHEMA_VERSION = 1
PROVENANCE_KEY_FILE = CONFIG_DIR / "provenance.key"
SIGNATURE_ALGORITHM = "hmac-sha256"
_SIGNATURE_FIELDS = ("signature", "signature_algorithm")


class ProvenanceKeyError(RuntimeError):
    """The server signing key exists but cannot be read/created right now.

    Never silently replaced by a fresh key: rotating the key invalidates every
    sidecar this installation ever signed, so "I could not open the file" must
    surface as an error instead of becoming a silent, permanent data loss.
    """


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read_key(key_path: Path) -> bytes | None:
    """Read the 32-byte key; ``None`` when the file does not exist.

    Raises :class:`ProvenanceKeyError` when the file exists but cannot be read.
    """
    try:
        raw_text = key_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ProvenanceKeyError(
            f"溯源签名密钥暂时不可读：{key_path.name}（{exc}），未重建以免历史凭据全部失效。"
        ) from exc
    try:
        raw = bytes.fromhex(raw_text)
    except ValueError:
        return b""
    return raw if len(raw) == 32 else b""


def _create_key_file(key_path: Path) -> bytes:
    """Create the key file exclusively; a concurrent creator wins the race.

    ``O_EXCL`` matters because two threads can synthesize their first line at
    the same time: without it both would generate a key, one would overwrite the
    other, and the first line's sidecar would never verify.
    """
    key = secrets.token_bytes(32)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        existing = _read_key(key_path)
        if existing:
            return existing
        raise ProvenanceKeyError(
            f"溯源签名密钥文件已存在但内容无效：{key_path.name}"
        ) from None
    except OSError as exc:
        raise ProvenanceKeyError(
            f"无法创建溯源签名密钥：{key_path.parent}（{exc}）"
        ) from exc
    try:
        os.write(descriptor, key.hex().encode("utf-8"))
    finally:
        os.close(descriptor)
    return key


def _quarantine_bad_key(key_path: Path) -> None:
    """Move an unparsable key aside before generating a replacement."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = key_path.with_name(f"{key_path.name}.corrupt-{stamp}")
    try:
        os.replace(key_path, backup)
    except OSError as exc:
        raise ProvenanceKeyError(
            f"溯源签名密钥内容无效且无法备份（{key_path.name}）：{exc}"
        ) from exc
    logger.error(
        "溯源签名密钥内容无效，已备份为 %s 并重建；旧凭据将无法通过校验。", backup.name
    )


def get_or_create_server_key(path: Path | None = None) -> bytes:
    """Return the 32-byte HMAC key, creating the hex key file on first use.

    Three distinct cases, deliberately not conflated:

    * file missing -> create it (``O_EXCL``, so concurrent first use is safe);
    * file exists but unreadable (``WinError 32``/``5``, IO error) -> raise
      :class:`ProvenanceKeyError`; the key is *not* rotated;
    * file exists but is not 32 hex bytes -> back it up as
      ``provenance.key.corrupt-<ts>`` and create a fresh key, because an
      unparsable key can never verify anything.
    """
    key_path = Path(path) if path is not None else PROVENANCE_KEY_FILE
    existing = _read_key(key_path)
    if existing is None:
        return _create_key_file(key_path)
    if len(existing) == 32:
        return existing
    _quarantine_bad_key(key_path)
    return _create_key_file(key_path)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(
    audio_path: Path,
    text: str,
    cfg: dict[str, Any],
    license_id: str | None = None,
    consent_id: str | None = None,
) -> dict[str, Any]:
    """Describe one synthesised audio file for the signed sidecar."""
    audio_path = Path(audio_path)
    return {
        "schema_version": PROVENANCE_SCHEMA_VERSION,
        "tool": "xianghua",
        "generated_at": _now_iso(),
        "file_name": audio_path.name,
        "file_bytes": audio_path.stat().st_size,
        "file_sha256": _file_sha256(audio_path),
        "text_sha256": hashlib.sha256(str(text).encode("utf-8")).hexdigest(),
        "voice_card_id": cfg.get("voice_card_id"),
        "voice_card_version": cfg.get("voice_card_version"),
        "accent_level": cfg.get("accent_level"),
        "text_lang": cfg.get("text_lang"),
        "license_id": license_id,
        "consent_id": consent_id,
    }


def _canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def sign_manifest(manifest: dict[str, Any], key: bytes) -> dict[str, Any]:
    """Return a signed copy of ``manifest``; the input dict is not mutated."""
    signed = dict(manifest)
    signature = hmac.new(
        key, _canonical_json(signed).encode("utf-8"), hashlib.sha256
    ).hexdigest()
    signed["signature"] = signature
    signed["signature_algorithm"] = SIGNATURE_ALGORITHM
    return signed


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    # Same pattern as voice_assets._atomic_write_json: unique tmp name next to
    # the target plus a short backoff so Windows antivirus/indexing scans do
    # not turn os.replace into a sporadic WinError 5.
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{uuid.uuid4().hex[:8]}")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.05 * (attempt + 1))


def _card_license_and_consent(voice_card_id: str) -> tuple[str | None, str | None]:
    """Look up license/consent on the voice card; any failure means (None, None).

    The import is deliberately deferred: core synthesis code must be able to
    call ``write_provenance`` without paying for the voice-asset import, and a
    missing or damaged card must never fail provenance writing.
    """
    try:
        from backend.services.voice_assets import VoiceCardStore

        card = VoiceCardStore().get(voice_card_id)
        return card.get("license_id"), card.get("consent_id")
    except Exception:
        return None, None


def write_provenance(
    audio_path: Path,
    text: str,
    cfg: dict[str, Any],
    license_id: str | None = None,
    consent_id: str | None = None,
    key_path: Path | None = None,
) -> Path:
    """Build, sign, and atomically write the sidecar next to ``audio_path``."""
    audio_path = Path(audio_path)
    voice_card_id = cfg.get("voice_card_id")
    if (license_id is None or consent_id is None) and voice_card_id:
        card_license, card_consent = _card_license_and_consent(str(voice_card_id))
        if license_id is None:
            license_id = card_license
        if consent_id is None:
            consent_id = card_consent
    manifest = build_manifest(
        audio_path, text, cfg, license_id=license_id, consent_id=consent_id
    )
    signed = sign_manifest(manifest, get_or_create_server_key(key_path))
    sidecar = audio_path.with_name(f"{audio_path.stem}.provenance.json")
    _atomic_write_json(sidecar, signed)
    return sidecar


def verify_provenance(audio_path: Path, sidecar_path: Path | None = None) -> dict[str, Any]:
    """Verify a sidecar against the current server key and the audio file.

    Checks run in order — sidecar exists, JSON parses, signature matches the
    content, file SHA-256 matches the audio — and the first failure wins, with
    a concrete Chinese reason.
    """
    audio_path = Path(audio_path)
    sidecar = (
        Path(sidecar_path)
        if sidecar_path is not None
        else audio_path.with_name(f"{audio_path.stem}.provenance.json")
    )
    if not sidecar.is_file():
        return {"valid": False, "reason": f"溯源凭据不存在：{sidecar.name}", "manifest": None}
    try:
        manifest = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"valid": False, "reason": "溯源凭据不是有效的 JSON。", "manifest": None}
    if not isinstance(manifest, dict):
        return {"valid": False, "reason": "溯源凭据结构无效。", "manifest": None}
    signature = manifest.get("signature")
    if not signature:
        return {"valid": False, "reason": "溯源凭据缺少签名。", "manifest": manifest}
    unsigned = {key: value for key, value in manifest.items() if key not in _SIGNATURE_FIELDS}
    try:
        server_key = get_or_create_server_key()
    except ProvenanceKeyError as exc:
        # A key we cannot read is not "the file was tampered with"; say what
        # actually happened instead of accusing the user's asset.
        return {"valid": False, "reason": f"服务端签名密钥不可用：{exc}", "manifest": manifest}
    expected = hmac.new(
        server_key,
        _canonical_json(unsigned).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(str(signature), expected):
        return {
            "valid": False,
            "reason": "签名校验失败：凭据内容与服务端签名不一致（内容可能被修改）。",
            "manifest": manifest,
        }
    if not audio_path.is_file():
        return {
            "valid": False,
            "reason": f"音频文件不存在：{audio_path.name}",
            "manifest": manifest,
        }
    if _file_sha256(audio_path) != manifest.get("file_sha256"):
        return {
            "valid": False,
            "reason": "文件校验失败：音频文件的 SHA-256 与凭据记录不一致，文件可能已被修改。",
            "manifest": manifest,
        }
    return {"valid": True, "reason": "校验通过。", "manifest": manifest}
