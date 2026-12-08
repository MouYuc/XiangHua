"""Child-process flags for the packaged desktop build.

The desktop shell launches the backend with ``pythonw.exe`` (see
``desktop/packaging/build_installer.ps1``), so the backend process owns **no
console**. A console-subsystem child (ffmpeg, git) started without
``CREATE_NO_WINDOW`` then gets a brand-new console allocated for it: on a
20-line synthesis run the user sees 20 black windows flash on screen.

``training.py`` and ``media_sessions.py`` already pass these flags explicitly;
this helper is the shared place for the code paths that were missed
(``core.save_audio``'s ffmpeg transcode and ``core``'s ``git apply``).

``stdin=DEVNULL`` is part of the same fix: with no console, ffmpeg's stdin is
not a keyboard and a child that reads it (ffmpeg without ``-nostdin``) must see
EOF immediately instead of inheriting a handle that never delivers one.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any


def subprocess_flags() -> dict[str, Any]:
    """Keyword arguments for ``subprocess.run``/``Popen`` that hide the child.

    Returns ``{}`` off Windows so call sites stay platform-neutral and POSIX
    behaviour is unchanged.
    """
    if os.name != "nt":
        return {}
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        "stdin": subprocess.DEVNULL,
    }
