"""A1/A2 路径分离（XIANGHUA_HOME）的验收测试。

``backend.infra.paths`` 的常量在 import 时绑定，所以进程内改环境变量不会生效——
涉及数据根的全部断言都用子进程跑（与打包形态"壳先设环境变量再拉起解释器"同构）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

RUN_CODE = """
import json, sys
sys.path.insert(0, {repo!r})
mode = sys.argv[1]
if mode == "paths":
    from backend.infra import paths
    print(json.dumps({{
        "data_home": str(paths.DATA_HOME),
        "config_dir": str(paths.CONFIG_DIR),
        "output_dir": str(paths.OUTPUT_DIR),
    }}))
elif mode == "config":
    from backend.services import config_store
    cfg = config_store.load_config()
    config_store.save_config({{"speed": 1.25}})
    from backend.infra import paths
    print(json.dumps({{
        "root_in_cfg": cfg["gpt_sovits_root"].startswith(sys.argv[2]),
        "saved_under_home": str(paths.CONFIG_FILE).startswith(sys.argv[2]),
        "config_exists": paths.CONFIG_FILE.is_file(),
    }}))
elif mode == "scan":
    from backend.infra.gptsovits_env import scan_gpt_sovits_roots
    from backend.infra.paths import REPO_ROOT
    fake = sys.argv[2]
    roots = scan_gpt_sovits_roots(REPO_ROOT)
    print(json.dumps({{
        "found": any(r["path"].replace("\\\\", "/").startswith(fake.replace("\\\\", "/")) for r in roots),
        "paths": [r["path"].replace("\\\\", "/") for r in roots],
    }}))
elif mode == "asr_dir":
    from backend.services import config_store
    config_store.save_config({{"gpt_sovits_root": sys.argv[2]}})
    from backend.services.reference_prompt import default_asr_dir
    print(json.dumps({{"asr_dir": str(default_asr_dir())}}))
elif mode == "defaults":
    from backend.infra import paths
    print(json.dumps({{
        "data_home": str(paths.DATA_HOME),
        "repo_root": str(paths.REPO_ROOT),
        "config_dir": str(paths.CONFIG_DIR),
        "output_dir": str(paths.OUTPUT_DIR),
    }}))
"""


def run_mode(mode: str, home: Path | None, *extra: str) -> dict:
    code = RUN_CODE.format(repo=str(REPO_ROOT))
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    # 子进程显式控制数据根：home=None 表示「未设置 XIANGHUA_HOME」（仓库布局回归）。
    env.pop("XIANGHUA_HOME", None)
    if home is not None:
        env["XIANGHUA_HOME"] = str(home)
    proc = subprocess.run(
        [sys.executable, "-c", code, mode, *extra],
        capture_output=True, text=True, env=env, cwd=str(REPO_ROOT), timeout=120,
    )
    if proc.returncode != 0:
        raise AssertionError(f"子进程失败 rc={proc.returncode}\n{proc.stderr[-2000:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class DataHomeSeparationTests(unittest.TestCase):
    """A1：XIANGHUA_HOME 把 .guangpu_webui/output 与引擎发现整体搬进数据根。"""

    def test_paths_constants_follow_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_mode("paths", Path(tmp))
            self.assertEqual(result["data_home"].lower(), str(Path(tmp).resolve()).lower())
            self.assertTrue(result["config_dir"].replace("\\", "/").startswith(result["data_home"].replace("\\", "/")))
            self.assertTrue(result["output_dir"].replace("\\", "/").startswith(result["data_home"].replace("\\", "/")))

    def test_config_store_lands_under_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_mode("config", Path(tmp), tmp)  # 子进程内 load+save
            self.assertTrue(
                Path(tmp, ".guangpu_webui", "config.json").is_file(),
                "save_config 未落进 XIANGHUA_HOME 下的 .guangpu_webui",
            )

    def test_engine_scan_includes_data_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 伪造一个最小可发现的引擎目录：数据根下 GPT-SoVITS/GPT_SoVITS/
            engine = Path(tmp) / "GPT-SoVITS"
            (engine / "GPT_SoVITS").mkdir(parents=True)
            result = run_mode("scan", Path(tmp), tmp)
            self.assertTrue(result["found"], result)

    def test_reference_prompt_follows_configured_engine_root(self):
        """A2：参考音配对清单目录跟随 gpt_sovits_root，不再写死仓库布局。"""
        with tempfile.TemporaryDirectory() as tmp:
            result = run_mode("asr_dir", Path(tmp), tmp)
            expected = (Path(tmp) / "custom_data" / "asr").resolve()
            self.assertEqual(
                Path(result["asr_dir"]).resolve(),
                expected,
                result,
            )


class RepoLayoutUnchangedTests(unittest.TestCase):
    """未设置 XIANGHUA_HOME 时一切保持仓库布局（现有行为回归）。

    必须走子进程：``tests/conftest.py`` 会给整个测试进程设临时 XIANGHUA_HOME
    （防污染真实数据），进程内的 ``paths.DATA_HOME`` 已不再是仓库根。
    """

    def test_default_data_home_is_repo_root(self):
        result = run_mode("defaults", None)
        repo_root = Path(result["repo_root"])
        self.assertEqual(Path(result["data_home"]), repo_root)
        self.assertEqual(Path(result["config_dir"]), repo_root / ".guangpu_webui")
        self.assertEqual(Path(result["output_dir"]), repo_root / "output")


if __name__ == "__main__":
    unittest.main()
