"""``backend.infra.proc.subprocess_flags()``：打包形态（pythonw）下不弹控制台。

安装版后端由 ``pythonw.exe`` 拉起（``desktop/packaging/build_installer.ps1``），
自身没有控制台；控制台子进程不传 ``CREATE_NO_WINDOW`` 时 Windows 会给它新分配
一个可见控制台窗口——合成 20 句就闪 20 次黑窗。
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.infra import proc


class SubprocessFlagsTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows-only behaviour")
    def test_windows_hides_the_console_and_closes_stdin(self) -> None:
        flags = proc.subprocess_flags()
        self.assertEqual(flags["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertIs(flags["stdin"], subprocess.DEVNULL)

    @unittest.skipIf(os.name == "nt", "POSIX runs with the inherited environment")
    def test_non_windows_adds_nothing(self) -> None:
        self.assertEqual(proc.subprocess_flags(), {})

    def test_flags_are_accepted_by_subprocess_run(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-c", "print('ok')"],
            capture_output=True,
            text=True,
            timeout=60,
            **proc.subprocess_flags(),
        )
        self.assertEqual(completed.returncode, 0)
        self.assertIn("ok", completed.stdout)

    def test_audio_and_git_call_sites_use_the_helper(self) -> None:
        """回归护栏：新增 ffmpeg/git 调用点最容易忘记这两行。"""
        for relative, marker in (
            ("backend/services/core.py", "**subprocess_flags()"),
            ("backend/services/batch_production.py", "**subprocess_flags()"),
        ):
            source = (REPO_ROOT / relative).read_text(encoding="utf-8")
            self.assertIn("from backend.infra.proc import subprocess_flags", source)
            self.assertIn(marker, source, relative)


if __name__ == "__main__":
    unittest.main()
