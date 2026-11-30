"""GPT-SoVITS 环境发现与默认路径推导。"""

import os
from pathlib import Path

from backend.infra.paths import DATA_HOME

_GPT_MODEL_DIRS = (
    "GPT_weights_v2Pro",
    "GPT_weights_v2ProPlus",
    "GPT_weights_v2",
    "GPT_weights_v3",
    "GPT_weights_v4",
    "GPT_weights",
)
_SOVITS_MODEL_DIRS = (
    "SoVITS_weights_v2Pro",
    "SoVITS_weights_v2ProPlus",
    "SoVITS_weights_v2",
    "SoVITS_weights_v3",
    "SoVITS_weights_v4",
    "SoVITS_weights",
)
_AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}


def scan_gpt_sovits_roots(project_root):
    """扫描可用 GPT-SoVITS 环境：项目根与数据根（XIANGHUA_HOME）的直接子目录。

    仓库/开发形态两者相同；安装形态引擎装在数据根下，两者都扫才能发现。
    """
    roots: list[Path] = []
    for base in (project_root, DATA_HOME):
        root = Path(base).expanduser()
        if not root.is_dir():
            continue
        if not any(os.path.normcase(str(root)) == os.path.normcase(str(known)) for known in roots):
            roots.append(root)

    candidates = []
    seen = set()
    for root in roots:
        for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if child.is_dir() and (child / "GPT_SoVITS").is_dir():
                key = os.path.normcase(str(child))
                if key in seen:
                    continue
                seen.add(key)
                candidates.append({"label": child.name, "path": str(child)})
    return candidates


def resolve_default_environment_root(project_root, configured_root=None):
    """解析默认 GPT-SoVITS 根目录：先尊重显式配置，再从项目根目录自动发现。"""
    configured = configured_root if configured_root is not None else os.environ.get("GPT_SOVITS_ROOT")
    if configured:
        return str(Path(configured).expanduser())
    candidates = scan_gpt_sovits_roots(project_root)
    if candidates:
        return candidates[0]["path"]
    # 扫描不到时的缺省引擎根：安装形态指向数据根（壳的引擎下载目标
    # DATA_HOME\GPT-SoVITS），否则「默认配置」会把引擎根持久化到安装目录下的
    # app\GPT-SoVITS，引擎下载完成后也对不上。仓库形态 DATA_HOME == REPO_ROOT，
    # 行为与历史完全一致。
    return str(Path(DATA_HOME).expanduser() / "GPT-SoVITS")


def _first_matching_file(root, directory_names, suffixes):
    for directory_name in directory_names:
        directory = root / directory_name
        if not directory.is_dir():
            continue
        files = sorted(
            (path for path in directory.iterdir() if path.is_file() and path.suffix.lower() in suffixes),
            key=lambda p: p.name.lower(),
        )
        if files:
            return str(files[0])
    return ""


def _first_audio(root):
    directory = root / "custom_data" / "sliced"
    if not directory.is_dir():
        return ""
    files = sorted(
        (path for path in directory.iterdir() if path.is_file() and path.suffix.lower() in _AUDIO_SUFFIXES),
        key=lambda p: p.name.lower(),
    )
    return str(files[0]) if files else ""


def _preserved_file(root, cfg, key):
    candidate = (cfg or {}).get(key, "")
    if not candidate:
        return ""
    path = Path(candidate).expanduser()
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return ""
    return str(path) if path.is_file() else ""


def derive_environment_config(selected_root, current_config=None):
    """从选中的环境目录推导模型和参考音频路径。"""
    root = Path(selected_root).expanduser()
    return {
        "gpt_sovits_root": str(root),
        "gpt_model": _preserved_file(root, current_config, "gpt_model")
        or _first_matching_file(root, _GPT_MODEL_DIRS, {".ckpt"}),
        "sovits_model": _preserved_file(root, current_config, "sovits_model")
        or _first_matching_file(root, _SOVITS_MODEL_DIRS, {".pth"}),
        "ref_audio": _preserved_file(root, current_config, "ref_audio") or _first_audio(root),
    }
