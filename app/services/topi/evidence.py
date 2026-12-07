"""B1 — trích bằng chứng từ transcript (lesson coding v2.1 + nút kỹ năng cho mỗi bài).

Nguồn: toptutor-main/60-output/prompts/lesson-coding-v2.md. Mô hình CHỈ gắn nhãn, không
chấm điểm; mọi nhãn có seg + quote nguyên văn; checker.py kiểm lại bằng code.
"""
import asyncio
import json
from typing import Any, Optional

from . import skill_map
from .llm import generate_json

SYSTEM = """You label a 1:1 maths lesson transcript in Vietnamese. Input: JSON segments, each {i, start, speaker, text}; speaker is tutor, student or unknown; the transcript is anonymised. You also get the skill-map node list (id — name — the error that shows a gap).

You label; you never score. Output ONE JSON object, no markdown.

1. Every label has "seg" (the segment index i) and "quote": the shortest VERBATIM words copied from that segment that prove the label, at most 25 words. No quote, no label. Never paraphrase a quote.
2. "exercises", in order: {id: "X1", start_seg, end_seg, quote (the words that pose the task, verbatim), kind: new_concept|practice|review, first_actor: pupil|tutor, first_help: none|hint|step|answer, result: pupil_alone|pupil_with_help|tutor_solved|not_finished|set_as_homework, skill_node: the ONE node id this exercise mainly practises, "" if unsure, also_nodes: [{node, seg, quote}: another node this exercise works on, ONLY with its own moment: seg is the segment where that skill is practised or a specific mistake in it shows (above all the earlier-grade root skill under a wrong step, the LOWEST-grade node whose sign matches it), quote the shortest verbatim words there; one question alone is not enough; never the moment used for another node; [] if none], mistake: if the pupil went wrong or needed help, what the pupil did wrong in a short plain Vietnamese phrase (e.g. "dùng công thức diện tích khi đề hỏi chu vi", "lấy cả giá trị bị loại khi kết luận nghiệm"), else "", mistake_seg, mistake_quote: the segment and verbatim words of the pupil's wrong step (else the tutor's words correcting it) that show the mistake, null if none}. A new exercise starts only when a new task is posed (read out, dictated, or named: "bài 3", "câu b"). Each lettered part is its own exercise. A follow-up question, hint, check or correction on the same task is NOT a new exercise. A worked example the tutor demonstrates is not an exercise. Homework tasks set at the end are not exercises.
3. "tutor_events": {type, seg, quote, exercise_id?, skill?, how?} with type one of question_open, question_check, self_answered, gives_answer, explain_prompt, error_pointed, error_resolved_by_tutor, homework_checked (how: pupil_fixes|marked_only), wrapup_by_pupil_prompt, wrapup_by_tutor, praise_process, praise_person, criticism_person, chance (skill: reads_task|plans|checks|explains|persists|asks_for_help). Every explain_prompt is ALSO a chance with skill explains on the same seg.
4. "pupil_events": {type, seg, quote, exercise_id?, ...} with type one of: response (skill, chance_seg, quality: full|partial|none), spontaneous_skill (skill), error (error_type: concept|method|calculation|sign_or_bracket|misread_task|notation|slip|did_not_finish; skill_node: the node of the operation or rule the pupil actually got WRONG, not the exercise's topic (a wrong product is a multiplication node even inside an addition or area task; a wrong square is a power node); earlier_grade: true|false; wrong: the wrong step as a short SymPy-style expression or equation if the pupil said one, else ""; right: the correct version, else ""; mistake: what the pupil did wrong in a short plain Vietnamese phrase), self_correction (after: error_pointed|none).
5. "homework_tasks": EVERY homework task the tutor sets, one entry per task, in the order said: {seg, quote, task, due, due_seg, due_quote}. "quote" = the tutor's verbatim words that set THIS task; "task" = a short plain description of it (e.g. "5 bài phân tích đa thức trên phiếu"); "due" = the deadline as said (e.g. "trước thứ Sáu"), null if none was said; "due_seg"/"due_quote" = the segment and verbatim words that state the deadline (often a later segment), null if none. One sentence that sets two tasks gives two entries with the same seg. Homework set or repeated anywhere in the lesson counts, not only at the end. [] if no homework is set.
4b. error_type: "sign_or_bracket" = a sign or bracket slip on a step the pupil knows (e.g. writes −(a − b) as −a − b); "method" = the wrong procedure or rule for the task (e.g. adds the denominators when adding fractions); "calculation" = an arithmetic slip (e.g. 7 × 8 = 54).
6. "flags": {type: tutor_math_error_uncorrected|criticism_person, seg, quote}.
6b. "taught_today": [{node, seg, quote}]: each skill the tutor INTRODUCES or EXPLAINS AS NEW in this lesson (a rule, formula or method the pupil is meeting now), with the first segment and verbatim words of the tutor's explanation. Not a reminder of something learnt before, not a homework check. [] if none.
7. Not audible, not labelled. Nothing about attention, memory, mood or any condition.
8. Check pass: re-read every label and its quote; remove any whose quote does not show it. Put the number removed in "check_pass_removed".

Schema: {"exercises": [], "tutor_events": [], "pupil_events": [], "homework_tasks": [], "flags": [], "taught_today": [], "check_pass_removed": 0}"""


# Một lần gọi cho cả buổi 2 tiếng làm mô hình làm tắt phần cuối: H9M (115 phút) chỉ được
# trích tới phút 88; H9HG (106 phút) một lần ra 0 bài tập vì mọi mốc đoạn đều sai (bad_seg)
# (toptutor-main, run 2026-12-07). Buổi dài hơn CHUNK_SEC được gửi thành nhiều phần.
CHUNK_SEC = 1800
LIST_KEYS = ("exercises", "tutor_events", "pupil_events", "homework_tasks", "flags", "taught_today")


def chunks(segments: list[dict[str, Any]], chunk_sec: float = CHUNK_SEC) -> list[tuple[int, int]]:
    """Cắt theo thời gian thành các khoảng [đầu, cuối) chỉ số đoạn; chỉ số vẫn là của cả buổi."""
    out, start = [], 0
    for i, s in enumerate(segments):
        if i > start and s.get("start", 0) - segments[start].get("start", 0) >= chunk_sec:
            out.append((start, i))
            start = i
    if start < len(segments):
        out.append((start, len(segments)))
    return out


def merge(parts: list[dict[str, Any]]) -> dict[str, Any]:
    """Ghép kết quả các phần; mã bài tập thành "P<phần>-<mã>" để exercise_id không trùng."""
    if len(parts) == 1:
        return parts[0]
    out: dict[str, Any] = {k: [] for k in LIST_KEYS}
    out["check_pass_removed"] = 0
    for n, part in enumerate(parts, 1):
        ids = {ex.get("id"): f"P{n}-{ex.get('id')}" for ex in part.get("exercises") or [] if ex.get("id")}
        for k in LIST_KEYS:
            for item in part.get(k) or []:
                item = dict(item)
                if k == "exercises" and item.get("id") in ids:
                    item["id"] = ids[item["id"]]
                elif item.get("exercise_id") in ids:
                    item["exercise_id"] = ids[item["exercise_id"]]
                out[k].append(item)
        out["check_pass_removed"] += int(part.get("check_pass_removed") or 0)
    return out


def build_prompt(segments: list[dict[str, Any]], grade: Optional[int], first: int = 0) -> str:
    segs = [{"i": first + i, "start": s.get("start", 0), "speaker": s.get("speaker", "unknown"), "text": s.get("text", "")}
            for i, s in enumerate(segments)]
    return (
        f"Lớp: {grade or 'không rõ'}\n\nDanh sách nút kỹ năng (id — tên — dấu hiệu):\n"
        f"{skill_map.prompt_list(grade)}\n\nTranscript:\n{json.dumps(segs, ensure_ascii=False)}"
    )


async def extract(client, *, model: str, segments: list[dict[str, Any]], grade: Optional[int]) -> dict[str, Any]:
    async def one(a: int, b: int) -> dict[str, Any]:
        part = await generate_json(client, model=model, feature="topi_evidence", system=SYSTEM,
                                   prompt=build_prompt(segments[a:b], grade, first=a), temperature=0.1)
        if not isinstance(part, dict):
            raise ValueError("evidence: model không trả object")
        return part
    raw = merge(list(await asyncio.gather(*(one(a, b) for a, b in chunks(segments)))))
    known = skill_map.by_id()
    for ex in raw.get("exercises") or []:
        if ex.get("skill_node") not in known:
            ex["skill_node"] = ""
        # Kỹ năng phụ chỉ giữ khi có khoảnh khắc riêng {node, seg, quote}; dạng cũ (chỉ mã) bị bỏ, vì
        # run 2026-12-07: lỗ hổng chỉ từ kỹ năng phụ 0 thật / 6 (chúng mượn kết quả và câu trích của cả bài).
        also = ex.get("also_nodes") if isinstance(ex.get("also_nodes"), list) else []
        kept, seen = [], {ex["skill_node"]}
        for a in also:
            if isinstance(a, dict) and a.get("node") in known and a["node"] not in seen \
                    and isinstance(a.get("seg"), int) and a.get("quote"):
                kept.append({"node": a["node"], "seg": a["seg"], "quote": a["quote"]})
                seen.add(a["node"])
        ex["also_nodes"] = kept
    for ev in raw.get("pupil_events") or []:
        if ev.get("skill_node") and ev["skill_node"] not in known:
            ev["skill_node"] = ""
    # j. Kỹ năng dạy mới trong buổi: giữ lần giảng đầu tiên của mỗi nút có trong bản đồ.
    taught: dict[str, dict] = {}
    for t in raw.get("taught_today") or []:
        if isinstance(t, dict) and t.get("node") in known and isinstance(t.get("seg"), int) and t.get("quote"):
            if t["node"] not in taught or t["seg"] < taught[t["node"]]["seg"]:
                taught[t["node"]] = {"node": t["node"], "seg": t["seg"], "quote": t["quote"]}
    raw["taught_today"] = sorted(taught.values(), key=lambda t: t["seg"])
    return raw
