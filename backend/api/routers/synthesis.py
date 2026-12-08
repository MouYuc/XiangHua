"""Synthesis jobs (blocking request + SSE stream) and whole-episode export."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from backend.api import deps
from backend.infra.version import APP_VERSION
from backend.schemas import (
    BatchExportRequest,
    SynthesisRequest,
)
from backend.services import (
    batch_production,
    core,
    reference_prompt,
    voice_assets,
)

router = APIRouter()


@router.get("/health")
def health() -> dict[str, str]:
    # version 供桌面壳/运维确认「装的包是哪个版本」；/docs 里也取同一来源。
    return {"status": "ok", "version": APP_VERSION}

@router.post("/batch/export")
def export_batch(request: BatchExportRequest) -> dict[str, Any]:
    snapshot = deps.SYNTHESIS_JOBS.snapshot(request.job_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="合成任务不存在。")
    outputs = snapshot.get("outputs") or []
    status = str(snapshot.get("status") or "")
    # 仍然禁止导出"还在跑"的任务（产物会被后来的结果改变，且旧测试/契约都要求
    # running → 409）；但取消/部分失败的任务已经不再变化，其中成功的句子是可以
    # 交付的——只要求"至少有一句成功"，而不再要求整个任务 done。
    if status not in {"done", "failed", "cancelled"}:
        raise HTTPException(status_code=409, detail="任务还没完成，暂时不能导出整集。")
    if not any(item.get("file") for item in outputs):
        raise HTTPException(status_code=400, detail="该任务没有成功输出的台词，无法导出。")
    output_dir = deps.exported_output_dir(snapshot, outputs)
    try:
        result = batch_production.export_episode(outputs, output_dir)
    except batch_production.BatchExportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    prefix = {
        "cancelled": "任务已取消，",
        "failed": "任务有失败句，",
    }.get(status, "")
    return {
        "message": f"{prefix}已导出 {result['line_count']} 句（{result['failed']} 句缺失被跳过）。",
        **deps._public_export_result(result),
    }

# ------------------------------------------------------ 多角色对话编排 ----

@router.post("/synthesis")
def synthesis(request: SynthesisRequest, http_request: Request) -> dict[str, Any]:
    readiness = core.SYNTHESIS_BACKEND.warmup_status()
    if readiness["status"] in {"warming", "failed"}:
        raise HTTPException(status_code=409, detail=readiness["message"])
    config = deps._merge_config(request)
    # VoiceCard / StylePack overlay: explicit request fields always win over
    # the card's stored defaults, which in turn win over the saved config.
    if request.voice_card_id or request.style_id:
        try:
            if request.voice_card_id:
                card = deps.VOICE_CARDS.get(request.voice_card_id)
                config = voice_assets.apply_voice_card(
                    config,
                    card,
                    explicit_fields=request.model_fields_set,
                    style_id=request.style_id,
                )
            else:
                pack = voice_assets.resolve_style_pack(request.style_id)
                config = voice_assets.apply_style_pack(
                    config, pack, request.model_fields_set
                )
        except voice_assets.VoiceAssetError as exc:
            raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
    try:
        prepared = deps.apply_voice_selection(
            config,
            request.text,
            request.voice_profile_id,
            request.accent_id,
        )
        # 参考音是合成的硬前提：没有它，逐句都会在引擎里失败，任务中心最后只剩
        # 一条"全部台词失败"的红色记录。入队前就拦住，给一条能照做的提示。
        ref_audio = str(prepared.config.get("ref_audio") or "").strip()
        if not ref_audio or not Path(ref_audio).expanduser().is_file():
            raise HTTPException(
                status_code=400,
                detail="还没有可用参考音，请先在声音库建档再生成。",
            )
        pair = reference_prompt.reference_pair_check(
            prepared.config.get("ref_audio"),
            prepared.config.get("ref_text"),
        )
        if pair["status"] == "mismatched":
            raise HTTPException(
                status_code=400,
                detail=f"参考音频与参考文本不匹配：{pair['message']} 清单原文：{pair['expected_text']}",
            )
        deps._record_api_key_chars(http_request, request.text)
        return deps._public_synthesis_snapshot(
            deps.SYNTHESIS_JOBS.start(prepared.config, prepared.text)
        )
    except (RuntimeError, ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

@router.get("/synthesis/status/{job_id}")
def synthesis_status(job_id: str) -> dict[str, Any]:
    snapshot = deps.SYNTHESIS_JOBS.snapshot(job_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="合成任务不存在。")
    return deps._public_synthesis_snapshot(snapshot)

@router.get("/synthesis/events/{job_id}")
async def synthesis_events(job_id: str) -> StreamingResponse:
    if deps.SYNTHESIS_JOBS.snapshot(job_id) is None:
        raise HTTPException(status_code=404, detail="合成任务不存在。")

    async def stream():
        async for event in deps.SYNTHESIS_JOBS.stream(job_id):
            yield f"data: {json.dumps(deps._public_synthesis_event(event), ensure_ascii=False)}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )
