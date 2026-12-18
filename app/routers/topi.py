"""Topi v1 — POST /api/v1/topi/run (backend gọi sau khi lưu transcript).

Server-to-server qua X-API-Key (middleware chung). Hợp đồng:
toptutor-main/60-output/specs/topi-api-contract.md
"""
import logging
import time

from fastapi import APIRouter, Depends, HTTPException

from ..core.config import get_settings
from ..core.dependencies import get_gemini_client
from ..models.topi import TopiChatRequest, TopiChatResponse, TopiRunRequest, TopiRunResponse, TopiRunV2Request
from ..services.topi import chat, llm, pipeline, v2_lean

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/topi")


@router.post("/run", response_model=TopiRunResponse)
async def run(body: TopiRunRequest, gemini=Depends(get_gemini_client)) -> TopiRunResponse:
    if not body.transcript.segments:
        raise HTTPException(status_code=400, detail="Transcript không có đoạn nào")
    s = get_settings()
    try:
        return await pipeline.run(gemini, body, evidence_model=s.topi_evidence_model, write_model=s.topi_write_model)
    except Exception as e:
        logger.exception("topi/run thất bại (lesson=%s)", body.lesson_id)
        raise HTTPException(status_code=502, detail=f"Topi thất bại ở bước bằng chứng: {e}")


@router.post("/chat", response_model=TopiChatResponse)
async def topi_chat(body: TopiChatRequest, gemini=Depends(get_gemini_client)) -> TopiChatResponse:
    """Hỏi Topi về một học sinh qua nhiều buổi (chỉ cho gia sư, không gửi phụ huynh)."""
    if body.focus_lesson_id and body.focus_lesson_id not in {L.lesson_id for L in body.lessons}:
        raise HTTPException(status_code=400, detail="focus_lesson_id không có trong lessons")
    s = get_settings()
    try:
        out = await chat.answer(
            gemini, student_id=body.student_id, grade=body.grade, question=body.question,
            lessons=[{**L.model_dump(), "segments": [x.model_dump() for x in L.segments]} for L in body.lessons],
            focus_lesson_id=body.focus_lesson_id,
            corrections=[c.model_dump() for c in body.corrections],
            history=[h.model_dump() for h in body.history],
            model=s.topi_chat_model, read_mode=s.topi_chat_read_mode, style=s.topi_chat_style,
        )
    except Exception as e:
        logger.exception("topi/chat thất bại (student=%s)", body.student_id)
        raise HTTPException(status_code=502, detail=f"Topi chat thất bại: {e}")
    return TopiChatResponse(**out)


@router.post("/run-v2")
async def run_v2(body: TopiRunV2Request, gemini=Depends(get_gemini_client)) -> dict:
    """Topi v2 (r12e) trên một buổi. Backend lưu nguyên văn vào recorder.topi_run (version v2-…);
    /chat dựng hồ sơ học sinh từ các kết quả này. Chạy ngầm: gia sư chưa thấy kết quả."""
    segs = [x.model_dump() for x in body.transcript.segments]
    if not segs:
        raise HTTPException(status_code=400, detail="Transcript không có đoạn nào")
    s = get_settings()
    token = llm.REQUEST_TIER.set(body.service_tier)
    until = llm.FLEX_UNTIL.set(time.monotonic() + getattr(s, "topi_flex_request_budget_seconds", 1200))
    try:
        out = await v2_lean.run_voted(gemini, segs, body.grade, model=s.topi_v2_model, n=body.runs or s.topi_v2_runs)
    except Exception as e:
        logger.exception("topi/run-v2 thất bại (lesson=%s)", body.lesson_id)
        raise HTTPException(status_code=502, detail=f"Topi v2 thất bại: {e}")
    finally:
        llm.REQUEST_TIER.reset(token)
        llm.FLEX_UNTIL.reset(until)
    return {"lesson_id": body.lesson_id, **out}
