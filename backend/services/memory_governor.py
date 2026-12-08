"""内存治理（UX e2e 实测：16GB/8GB 目标机上后端提交 10GB+，系统 94% → 换页 →
合成慢、训练被拖垮。用户批准 ①②③）：

① Whisper（large-v3，转写专用）用后空闲自动卸载——实现在 whisper_cache（本模块
   只做快照与手动入口的转发）；
② 训练会话前卸载全部推理常驻、训练结束恢复引擎预热——训练子进程本就需要独占
   内存与显存，推理常驻（引擎 ~3-4GB + 读回 ~1GB）是纯粹的互相拖垮；
③ /api/memory：常驻构成逐项可见 + 手动卸载开关（routers/system.py 消费本模块）。

ERes2NetV2 说话人嵌入（~0.3GB，随媒体会话实例驻留）暂不纳入（体积小、生命周期
挂在会话对象上），列为后续项。
"""

from __future__ import annotations

import logging
from typing import Any

from backend.services import whisper_cache

logger = logging.getLogger(__name__)


def _commit_mb() -> int:
    """本进程当前提交内存（Windows PrivateMemorySize；非 Windows 返回 0）。"""
    try:
        import os

        import psutil

        proc = psutil.Process(os.getpid())
        try:
            return int(proc.memory_full_info().private / (1024 * 1024))
        except AttributeError:  # 非 Windows：private 字段不存在
            return 0
    except Exception:
        return 0


def snapshot() -> dict[str, Any]:
    """常驻构成逐项可见（③ 的数据面）。只读、绝不触发加载。"""
    from backend.services.core import READBACK_JUDGE, SYNTHESIS_BACKEND

    return {
        "commit_mb": _commit_mb(),
        "engine": {
            "status": SYNTHESIS_BACKEND.warmup_status().get("status", ""),
            "loaded_root": SYNTHESIS_BACKEND.loaded_root(),
        },
        "readback": READBACK_JUDGE.status(),
        "whisper": {"resident": whisper_cache.is_loaded()},
    }


def unload(targets: list[str] | None = None) -> dict[str, Any]:
    """手动卸载常驻（③ 的动作面）。targets 为空 = 全部推理常驻。

    目标：engine（GPT-SoVITS 管线）、readback（SenseVoice 读回）、whisper（转写）。
    返回逐项结果（卸载前是否确有驻留），供 API 回显与排障。
    """
    from backend.services.core import READBACK_JUDGE, SYNTHESIS_BACKEND

    wanted = set(targets or ("engine", "readback", "whisper"))
    result: dict[str, Any] = {}
    if "engine" in wanted:
        result["engine"] = SYNTHESIS_BACKEND.unload()
    if "readback" in wanted:
        result["readback"] = READBACK_JUDGE.unload()
    if "whisper" in wanted:
        result["whisper"] = whisper_cache.unload_whisper()
    result["commit_mb"] = _commit_mb()
    logger.info("内存治理：已卸载 %s", {k: v for k, v in result.items() if k != "commit_mb"})
    return result


def prepare_for_training() -> dict[str, Any]:
    """训练会话开始前：卸载全部推理常驻（②）。

    训练子进程需要独占内存/显存，推理常驻是纯粹互相拖垮。引擎卸载后 warmup
    回 idle；训练结束后 restore_after_training() 会自动重新预热。
    """
    result = unload()
    logger.info("内存治理：进入训练会话，推理常驻已卸载")
    return result


def restore_after_training() -> dict[str, Any]:
    """训练会话结束（done/failed/cancelled）：重新预热引擎（读回/whisper 懒加载）。

    start_warmup 自带 warming 幂等；失败状态由 warmup_status 对外可见。
    """
    from backend.services import config_store
    from backend.services.core import SYNTHESIS_BACKEND

    status = SYNTHESIS_BACKEND.start_warmup(config_store.load_config())
    logger.info("内存治理：训练结束，引擎重新预热（%s）", status.get("status"))
    return status

