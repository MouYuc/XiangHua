"""从 .venv 已安装产物合成 cp310-win_amd64 wheel（无源码编译路径）。

wheel = zip(包目录 + 顶层 .pyd + dist-info)。RECORD/METADATA/WHEEL 均取自
.venv 现成 dist-info（哈希与内容一致），合法性与已安装形态完全等价。
产物：desktop/shell/wheelhouse/*.whl（随后上传引擎托管仓随引擎分发）。
"""
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent          # desktop\shell
REPO = HERE.parents[1]                          # 仓库根
SRC = REPO / ".venv" / "Lib" / "site-packages"
OUT = HERE / "wheelhouse"
OUT.mkdir(parents=True, exist_ok=True)

# (发行名, 版本, wheel 文件名, 包目录, 顶层文件)
JOBS = [
    ("pyopenjtalk", "0.4.1", "pyopenjtalk-0.4.1-cp310-cp310-win_amd64.whl",
     ["pyopenjtalk"], []),
    ("jieba-fast", "0.53", "jieba_fast-0.53-cp310-cp310-win_amd64.whl",
     ["jieba_fast"], ["_jieba_fast_functions_py3.cp310-win_amd64.pyd"]),
    ("eunjeon", "0.4.0", "eunjeon-0.4.0-cp310-cp310-win_amd64.whl",
     ["eunjeon"], []),
]


def build(dist: str, ver: str, whl_name: str, pkgs: list[str], roots: list[str]) -> None:
    dist_info = SRC / f"{dist.replace('-', '_')}-{ver}.dist-info"
    assert dist_info.is_dir(), f"缺 dist-info: {dist_info}"
    whl = OUT / whl_name
    with zipfile.ZipFile(whl, "w", zipfile.ZIP_DEFLATED) as zf:
        for pkg in pkgs:
            d = SRC / pkg
            assert d.is_dir(), f"缺包目录: {d}"
            for f in d.rglob("*"):
                if f.is_file() and "__pycache__" not in f.parts:
                    zf.write(f, f.relative_to(SRC).as_posix())
        for root in roots:
            f = SRC / root
            assert f.is_file(), f"缺顶层文件: {f}"
            zf.write(f, root)
        di = SRC / dist_info.name
        for f in di.rglob("*"):
            if f.is_file():
                zf.write(f, f"{dist_info.name}/{f.relative_to(di).as_posix()}")
    print(f"OK {whl.name}（{whl.stat().st_size / 1e6:.1f} MB）")


for job in JOBS:
    build(*job)

# —— 验证：解压到临时目录 + runtime python 逐个导入 ——
rt_py = REPO / "desktop" / "e2e" / "app" / "runtime" / "python.exe"
if not rt_py.is_file():
    rt_py = REPO / ".venv" / "Scripts" / "python.exe"
with tempfile.TemporaryDirectory() as td:
    for job in JOBS:
        with zipfile.ZipFile(OUT / job[2]) as zf:
            zf.extractall(td)
    code = ("import pyopenjtalk, jieba_fast, eunjeon; "
            "print('WHEELHOUSE IMPORT OK')")
    r = subprocess.run([str(rt_py), "-c", code], capture_output=True, text=True,
                       env={"PYTHONPATH": td, "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")})
    print(r.stdout.strip() or r.stderr.strip()[-300:])
