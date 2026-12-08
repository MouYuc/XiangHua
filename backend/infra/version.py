"""应用版本号的唯一来源。

README、桌面安装包（``desktop/packaging/installer.iss`` / ``build_installer.ps1``）
与运行期（FastAPI ``/docs``、``GET /api/health``）都取这一处，
避免出现「仓库写新版、安装包却是旧版」这类漂移。

改版本时同时要做三件事：
1. 这里改 ``APP_VERSION``；
2. ``frontend/src/lib/version.ts`` 的 ``APP_VERSION`` 同步（设置弹窗页脚展示）；
3. ``desktop/packaging/installer.iss`` 与 ``build_installer.ps1`` 的默认 ``Version`` 同步。
"""

from __future__ import annotations

#: 当前版本。格式为「数字版本 + 可选阶段标签」，安装包文件名会把空格换成连字符
#: （例如 ``XiangHua-1.0.0-beta-setup.exe``）。
APP_VERSION = "1.0.0 beta"
