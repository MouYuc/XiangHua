"""壳共享配置解析（纯模块：不 import pywebview，不依赖 GUI 环境）。

自 desktop/legacy/app_launcher_v2.py（旧壳已退役）的配置解析段整体平移，行为保持：
  * conf 位于脚本目录上一级（<root>\\xianghua.conf，launcher.cs 同款约定）；
  * python/script/workdir 的相对路径按 conf 所在目录（base）解析；
  * home= 空值/未设 → XIANGHUA_HOME → 回落 workdir（仓库布局语义不变）。

注意：本文件顶部**不用** `from __future__ import annotations` +
函数内导入第三方类的组合——注解字符串化会让 FastAPI 参数解析降级
（spike S1 实测 422，见 docs/DESKTOP_SHELL_THIN_PLAN.md §3.1）。
"""

import os
from dataclasses import dataclass
from pathlib import Path


def load_conf(conf_path: Path) -> dict[str, str]:
    """解析 xianghua.conf；键小写、值 expandvars，相对路径按 conf 目录落位。"""
    conf: dict[str, str] = {}
    if not conf_path.is_file():
        return conf
    base = conf_path.parent
    for raw in conf_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        eq = line.find("=")
        if eq <= 0:
            continue
        key = line[:eq].strip().lower()
        val = os.path.expandvars(line[eq + 1:].strip())
        # 安装版 conf 用相对路径（相对 <root>）；engine_repo 是仓库 id 绝不能当路径解析；
        # 便携/dev conf 写的是绝对路径，不受影响。
        if key in ("python", "script", "workdir") and val and not Path(val).is_absolute():
            val = str((base / val).resolve())
        conf[key] = val
    return conf


@dataclass(frozen=True)
class ShellConfig:
    preview_dir: Path   # launcher/app 代码所在目录（打包形态 = <root>\\app）
    workdir: Path       # 后端代码根（cwd of uvicorn）
    python_exe: Path
    uv_exe: Path
    bin_dir: Path       # 随包/首启下载 ffmpeg 的目录（<root>\\bin）
    data_home: Path     # 数据根（XIANGHUA_HOME / %LOCALAPPDATA%\\XiangHua / 仓库布局）
    engine_repo: str    # ModelScope 引擎托管仓 "<空间>/<仓库>"，空 = 引擎手动放置
    conf_path: Path | None = None  # 实际读取的 conf；env/adopt 持久化 python= 时写回这里


def save_python(conf_path: Path, python_exe: Path) -> None:
    """把复用的本机环境 python 写回 conf（首启采纳后，二三次启动直接用）。"""
    conf_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    seen_python = False
    if conf_path.is_file():
        for raw in conf_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if raw.strip().lower().startswith("python="):
                lines.append(f"python={python_exe}")
                seen_python = True
            else:
                lines.append(raw)
    if not seen_python:
        lines.append(f"python={python_exe}")
    conf_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def resolve(preview_dir: Path, conf_path: Path | None = None,
            fallback_python: Path | None = None) -> ShellConfig:
    """由 launcher 脚本位置推导全部路径常量（原 launcher 模块级逻辑原样平移）。"""
    conf = load_conf(conf_path or (preview_dir.parent / "xianghua.conf"))
    workdir = Path(conf.get("workdir") or preview_dir)
    python_exe = Path(conf.get("python") or fallback_python or sys_executable())
    runtime_dir = python_exe.parent
    uv_exe = runtime_dir / "uv.exe"
    if not uv_exe.is_file():
        uv_exe = runtime_dir / "Scripts" / "uv.exe"
    bin_dir = workdir.parent / "bin"
    data_home = Path(conf.get("home") or os.environ.get("XIANGHUA_HOME") or workdir).expanduser()
    engine_repo = (conf.get("engine_repo") or os.environ.get("XIANGHUA_ENGINE_REPO") or "").strip()
    return ShellConfig(
        preview_dir=preview_dir,
        workdir=workdir,
        python_exe=python_exe,
        uv_exe=uv_exe,
        bin_dir=bin_dir,
        data_home=data_home,
        engine_repo=engine_repo,
        conf_path=conf_path or (preview_dir.parent / "xianghua.conf"),
    )


def sys_executable() -> Path:
    import sys

    return Path(sys.executable)
