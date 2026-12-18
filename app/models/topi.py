"""Topi v1 — schema cho POST /api/v1/topi/run.

Hợp đồng: toptutor-main/60-output/specs/topi-api-contract.md. Đổi tên field thì sửa
hợp đồng trước.
"""
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

Speaker = Literal["tutor", "student", "unknown"]
Level = Literal["to_do", "improving", "standard", "mastered"]
Outcome = Literal["alone", "hint", "wrong"]


class Segment(BaseModel):
    start: float = 0.0
    speaker: str = "unknown"
    text: str = ""


class Transcript(BaseModel):
    segments: list[Segment] = Field(default_factory=list)


class Observation(BaseModel):
    lesson_date: str
    outcome: Outcome
    exercise_id: Optional[str] = None


class SkillState(BaseModel):
    node: str
    level: Level
    first_seen: Optional[str] = None
    last_change: Optional[str] = None
    standard_since: Optional[str] = None
    observations: list[Observation] = Field(default_factory=list)


class LastHomework(BaseModel):
    quote: str = ""


class TopiRunRequest(BaseModel):
    lesson_id: str
    student_id: Optional[str] = None
    lesson_date: str
    grade: Optional[int] = None
    subject: str = "math"
    duration_sec: Optional[int] = None
    booked_min: Optional[int] = None
    transcript: Transcript
    skill_states: list[SkillState] = Field(default_factory=list)
    last_homework: Optional[LastHomework] = None
    outputs: list[Literal["report", "skills", "plan", "tips"]] = Field(
        default_factory=lambda: ["report", "skills", "plan", "tips"]
    )


class TopiRunResponse(BaseModel):
    lesson_id: str
    version: str
    models: dict[str, str]
    evidence: Optional[dict[str, Any]] = None
    report: Optional[dict[str, Any]] = None
    skills: Optional[dict[str, Any]] = None
    plan: Optional[dict[str, Any]] = None
    tips: Optional[dict[str, Any]] = None
    errors: dict[str, str] = Field(default_factory=dict)


class TopiChatLesson(BaseModel):
    """Một buổi của học sinh: kết quả Topi v2 đã lưu và bản ghi của buổi đó."""
    lesson_id: str
    date: str
    duration_sec: Optional[int] = None
    topi: dict[str, Any] = Field(default_factory=dict)
    segments: list[Segment] = Field(default_factory=list)


class TopiChatCorrection(BaseModel):
    """Sự kiện sửa của gia sư: not_a_gap | add_gap (bản gốc của Topi vẫn giữ)."""
    lesson: str
    skill: str
    kind: Literal["not_a_gap", "add_gap"]
    by: Optional[str] = None
    at: Optional[str] = None
    note: Optional[str] = None


class TopiChatTurn(BaseModel):
    """Một lượt hỏi đáp trước trong cuộc chat (app gửi tối đa vài lượt gần nhất)."""
    question: str
    answer: str
    lessons_read: list[str] = Field(default_factory=list)


class TopiChatRequest(BaseModel):
    student_id: str
    grade: Optional[int] = None
    question: str = Field(min_length=1, max_length=1000)
    lessons: list[TopiChatLesson] = Field(min_length=1)
    focus_lesson_id: Optional[str] = None
    corrections: list[TopiChatCorrection] = Field(default_factory=list)
    history: list[TopiChatTurn] = Field(default_factory=list)


class TopiChatResponse(BaseModel):
    answer: str
    sentences: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    lessons_read: list[str] = Field(default_factory=list)
    reading: dict[str, Any] = Field(default_factory=dict)
    skills: list[str] = Field(default_factory=list)
    unsure: str = ""
    citation_check: dict[str, Any] = Field(default_factory=dict)
    model: str


class TopiRunV2Request(BaseModel):
    """Topi v2 trên một buổi: trả nguyên kết quả v2 (map, chains, plan...) để backend lưu và chat dùng.
    runs và service_tier: bên gọi chọn (không gửi = cài đặt topi_v2_runs, topi_v2_service_tier của máy chủ)."""
    lesson_id: str
    grade: Optional[int] = None
    transcript: Transcript
    runs: Optional[int] = Field(default=None, ge=1, le=5)
    service_tier: Optional[Literal["flex", "default"]] = None
