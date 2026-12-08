"""确保 GPT-SoVITS 英文 G2P 所需的 NLTK 数据包就位。

背景（2026-12-01 用户现场）：GPT-SoVITS 的 ``text/english.py`` 调
``nltk.pos_tag``；NLTK ≥3.9 该接口需要资源 ``taggers/averaged_perceptron_tagger_eng``。
引擎仓（XiangHua-Engine）不带这份数据，桌面安装形态也不带——台词里只要有一句
混语（``<en>…</en>``）标签，该句合成必然 ``LookupError``（其余中文句不受影响）。

策略：在引擎首次加载前把数据补进**数据根**（``DATA_HOME/nltk_data``，卸载与
升级都不触碰），并注册进 ``nltk.data.path``。下载失败不抛异常、不阻塞合成，
只记日志——离线机器行为与修复前一致，由 ``doctor``/报错信息兜底。
"""

from __future__ import annotations

import os
import shutil
import threading
import urllib.request
import zipfile
from io import BytesIO
from pathlib import Path

from backend.infra.logging import get_logger
from backend.infra.paths import DATA_HOME

logger = get_logger("infra.nltk_data")

#: NLTK 资源在 nltk_data 里的相对位置。
RESOURCE_DIR = "taggers/averaged_perceptron_tagger_eng"

#: raw.githubusercontent 在常见网络下直连不可达（2026-12-01 实测），
#: jsdelivr 的 gh-pages 镜像优先。
URLS = (
    "https://cdn.jsdelivr.net/gh/nltk/nltk_data@gh-pages/packages/taggers/averaged_perceptron_tagger_eng.zip",
    "https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/packages/taggers/averaged_perceptron_tagger_eng.zip",
)

#: 资产站会 403 默认的 ``Python-urllib`` UA（与 bootstrap_assets 同一教训）。
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_lock = threading.Lock()
_ready = False


def nltk_home() -> Path:
    """数据根下的 nltk_data 目录。"""
    return DATA_HOME / "nltk_data"


def target_dir() -> Path:
    """标注器资源应落地的目录。"""
    return nltk_home() / RESOURCE_DIR


def is_present(dir: Path | None = None) -> bool:
    """NLTK 3.9+ 的 eng 资源以 ``*.classes.json`` 等三件套存在。"""
    d = dir if dir is not None else target_dir()
    return (d / "averaged_perceptron_tagger_eng.classes.json").is_file()


def register_nltk_path(root: Path | None = None) -> None:
    """把 nltk_data 根注册进当前进程的 NLTK 搜索路径与环境变量。"""
    root_str = str(root) if root is not None else str(nltk_home())
    os.environ.setdefault("NLTK_DATA", root_str)
    try:
        import nltk.data

        if root_str not in nltk.data.path:
            nltk.data.path.insert(0, root_str)
    except Exception:  # pragma: no cover - 精简 CI 环境可能没装 nltk
        pass


def _bundled_zip() -> Path:
    """随安装包分发的资源副本（app/assets/nltk/，dev 形态即仓库根 assets/）。"""
    return Path(__file__).resolve().parents[2] / "assets" / "nltk" / (
        "averaged_perceptron_tagger_eng.zip"
    )


def _download_bytes() -> bytes:
    data = None
    last_error: Exception | None = None
    for url in URLS:
        try:
            req = urllib.request.Request(url)
            req.add_header("User-Agent", _USER_AGENT)
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
            break
        except Exception as exc:
            last_error = exc
            logger.warning("nltk_data 下载源失败: %s (%s)", url, exc)
    if data is None:
        raise RuntimeError(f"averaged_perceptron_tagger_eng 下载失败: {last_error}")
    return data


def _extract_zip(data: bytes, dir: Path) -> None:
    # nltk_data 资源包顶层自带同名目录（averaged_perceptron_tagger_eng/…），
    # 解压后把该目录整体提到目标位；老格式资源无顶层目录时直接落位。
    part = dir.with_name(dir.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    try:
        with zipfile.ZipFile(BytesIO(data)) as zf:
            zf.extractall(part)
        inner = part / "averaged_perceptron_tagger_eng"
        src = inner if inner.is_dir() else part
        shutil.rmtree(dir, ignore_errors=True)
        os.replace(src, dir)
    finally:
        shutil.rmtree(part, ignore_errors=True)


def ensure() -> bool:
    """幂等地确保标注器数据就位并注册搜索路径；失败返回 False 不抛出。

    就位顺序：已存在 → 安装包内置副本（纯离线空白机）→ 网络下载（兜底）。
    """
    global _ready
    if _ready:
        return True
    with _lock:
        if _ready:
            return True
        if is_present():
            register_nltk_path()
            _ready = True
            return True
        try:
            data: bytes | None = None
            bundled = _bundled_zip()
            if bundled.is_file():
                data = bundled.read_bytes()
            else:
                data = _download_bytes()
            _extract_zip(data, target_dir())
        except Exception as exc:
            logger.warning(
                "NLTK 英文词性标注器缺失且自动补齐失败（含 <en> 的句子会合成失败）: %s", exc
            )
            return False
        register_nltk_path()
        _ready = True
        logger.info("NLTK 英文词性标注器已补齐: %s", target_dir())
        return True
