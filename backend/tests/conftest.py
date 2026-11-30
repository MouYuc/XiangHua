"""Shared test configuration.

The synthesis core writes signed provenance sidecars next to every output by
default. That is the production behaviour, but unit tests must not create a
server key inside the real ``.guangpu_webui`` config dir, so the sidecar is
disabled for the whole test run here. ``test_provenance.py`` exercises the
provenance module itself against temporary directories and is unaffected.

**运行时数据隔离（2026-11-30 提交前审计）**：整套测试此前会写用户真实数据——
``test_core_architecture_contracts`` 直接调用真实 ``synthesize_lines``，没有 mock
history / download 写入，于是 ``.guangpu_webui/history.json`` 里堆了几十条
``%TEMP%\\tmp...`` 垃圾路径（实测 85 条里 42 条，一次审计跑测试又添 3 条）。
``backend.infra.paths`` 的常量在 import 时绑定，所以必须**在 backend 首次被 import
之前**把数据根指到临时目录——本文件由 pytest 在收集测试之前加载，时序满足。
需要检查「未设置 XIANGHUA_HOME 时的仓库布局」的用例请走子进程并显式传 env
（见 ``test_paths_data_home.py``）。
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

os.environ.setdefault("XIANGHUA_PROVENANCE", "0")

# 数据根 → 临时目录：.guangpu_webui / output / 训练状态 / 下载凭据全部隔离，
# 测试永远不会再碰用户真实历史与配置。
_TEST_HOME = tempfile.mkdtemp(prefix="xianghua-test-home-")
os.environ["XIANGHUA_HOME"] = _TEST_HOME
# 这些 env 会改变 default_config 的分支（模型/参考音回落）；测试统一清空，
# 需要特定取值的用例自己 patch.dict。
for _name in ("GPT_MODEL", "SOVITS_MODEL", "REF_AUDIO", "REF_TEXT", "GPT_SOVITS_ROOT"):
    os.environ.pop(_name, None)
atexit.register(shutil.rmtree, _TEST_HOME, ignore_errors=True)
