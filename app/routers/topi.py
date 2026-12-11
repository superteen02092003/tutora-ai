"""Topi v1 — POST /api/v1/topi/run (backend gọi sau khi lưu transcript).

Server-to-server qua X-API-Key (middleware chung). Hợp đồng:
toptutor-main/60-output/specs/topi-api-contract.md
"""
import logging

from fastapi import APIRouter, Depends, HTTPException

from ..core.config import get_settings
from ..core.dependencies import get_gemini_client
from ..models.topi import TopiChatRequest, TopiChatResponse, TopiRunRequest, TopiRunResponse
from ..services.topi import chat, pipeline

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
            model=getattr(s, "topi_chat_model", None) or "gpt-6-luna",
        )
    except Exception as e:
        logger.exception("topi/chat thất bại (student=%s)", body.student_id)
        raise HTTPException(status_code=502, detail=f"Topi chat thất bại: {e}")
    return TopiChatResponse(**out)
