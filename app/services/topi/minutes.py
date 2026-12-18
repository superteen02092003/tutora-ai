"""Topi v2, last step: the lesson's minutes for the TUTOR (the app's "Tóm tắt buổi" tab and "Em đang làm tốt").

Written from the transcript and from the gaps Topi has already checked, in one call, so the app's two tabs cannot
contradict each other. On 2026-12-13 Gemini's minutes said a pupil "áp dụng thành thạo" the identities that Topi's
first gap was about, and named a topic (square roots) no one had said.

Every strength, tutor comment and decision cites the turn it rests on; code drops one whose quote is not in that turn.
Keys are the backend's TutorSessionMinutes (camelCase), so the backend stores the block as it is.
"""
import json
import re
import unicodedata
from typing import Any, Optional

MAX_SECTIONS, MAX_DETAILS, MAX_STRENGTHS, MAX_COMMENTS, MAX_DECISIONS, MAX_KEY_POINTS = 8, 6, 2, 5, 6, 6

SYSTEM = """You write the minutes of one 1:1 maths lesson in Vietnam, in Vietnamese, for the TUTOR who taught it. You get the machine transcript (segments {i, t, sp: GS tutor | HS pupil, x}; words may be misheard), the problems worked on, the gaps another step has already checked, and the homework found.

Output ONE JSON object, no markdown:
{"summary": "2-4 sentences: what the lesson was about, how it went, where it ended",
 "sections": [{"title": "", "details": ["", ""]}],
 "strengths": [{"text": "", "seg": i, "quote": ""}],
 "tutorComments": [{"text": "", "seg": i, "quote": ""}],
 "decisions": [{"text": "", "seg": i, "quote": ""}],
 "keyPoints": [""]}

Rules:
- Call the tutor "bạn" and the pupil "em". Never "gia sư", "học sinh", "con", "bé", "thầy", "cô".
- Never write about the pupil's attention, memory, mood, ability or any condition ("mất tập trung", "hay quên", "lười"), even when the tutor said it: write what em did instead.
- Only what was said. Name a topic, number or exercise only if it is in the transcript or the problem list. Misheard or unclear words: leave the point out.
- sections: 2-6 parts in time order, each with 1-4 short details: what you two worked on, what em did, where em got stuck.
- strengths: 1-2 things em did WELL on their own, each resting on one pupil (HS) turn: "seg" is that turn, "quote" its exact words. The tutor knows what em has drilled, so tell them what they would want to notice, in this order:
  1. how em learns: asks about the step em does not understand, says why, asks again about something that does not fit (write only what em asked about, "em hỏi lại về dấu", never that you said it wrong), finds an own mistake, tries another way;
  2. a step em found alone in a problem that was new or hard today.
  NOT a strength: recalling or applying a formula em has practised many times, a step right after the tutor's reminder or hint, a small sum, a read-out result. (The tutor of a lesson, 2026-12-13: such points are "not needed, I had em do it again and again and reminded em"; what em does well is "asking me about what em does not understand".)
  Say what em did at that moment, not a trait, and never say em is good at a skill listed in "gaps". Nearly every lesson has one; [] if em did nothing on their own.
- tutorComments: 0-5 reminders or advice you (GS) gave em about how to work ("kiểm tra lại dấu"), each with the GS turn it rests on. Not explanations of the maths.
- decisions: 0-6 things the two of you settled: homework, the next lesson's time or content, a test date. Each with its turn. The homework given belongs here. [] if none.
- keyPoints: 2-5 pieces of knowledge from the lesson worth remembering.
- Never mention a mistake the tutor made.
- Formulas with real superscripts and signs: a² − b², (a − b)³. No "^", no "*"."""

_SUP = str.maketrans("0123456789n", "⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ")


def pretty_maths(text: str) -> str:
    """a^2*b - 3*x -> a²b − 3x: the app shows plain text, so a formula must read as one."""
    text = re.sub(r"\^\(?([0-9]+|n)\)?", lambda m: m.group(1).translate(_SUP), text or "")
    text = re.sub(r"(?<=[0-9a-zA-Z)⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ])\s*\*\s*(?=[a-zA-Z(])", "", text)
    text = re.sub(r"(?<=[0-9a-zA-Z)⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ])\s*\*\s*(?=[0-9])", "·", text)
    return re.sub(r"(?<=[0-9a-zA-Z)⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ]) - (?=[0-9a-zA-Z(])", " − ", text)


def tidy(text: str) -> str:
    """pretty_maths, and no segment numbers: "Ở đoạn 14, bạn…" means nothing to the tutor."""
    text = re.sub(r"\b([Ởở]|[Tt]ại|[Ss]au|[Tt]rong) (đoạn|lượt) \d+\b", r"\1 \2 này", text or "")
    return pretty_maths(text)


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", unicodedata.normalize("NFC", s or "").lower()).split())


def _cited(items: Any, segments: list[dict], speaker: Optional[str], most: int, key: str, dropped: list) -> list[str]:
    out = []
    for x in items if isinstance(items, list) else []:
        text = " ".join(str((x or {}).get("text") or "").split()) if isinstance(x, dict) else ""
        if not text:
            continue
        seg, quote = x.get("seg"), _norm(x.get("quote"))
        ok = isinstance(seg, int) and 0 <= seg < len(segments) and bool(quote)
        # The model is sometimes one turn off: the quote decides.
        near = [i for i in (seg, seg - 1, seg + 1) if 0 <= i < len(segments)] if ok else []
        if not any(quote in _norm(segments[i].get("text")) and (speaker is None or segments[i].get("speaker") == speaker) for i in near):
            dropped.append({"step": "S5", "label": key, "reason": "quote_not_in_turn", "text": text[:80]})
            continue
        out.append(tidy(text))
    return out[:most]


def _texts(items: Any, most: int) -> list[str]:
    return [tidy(" ".join(str(x).split())) for x in (items if isinstance(items, list) else []) if str(x or "").strip()][:most]


async def write(llm, model: str, segments: list[dict], problems: list[dict], gaps: list[dict], homework: list[dict],
                seg_json: str) -> tuple[Optional[dict], list]:
    dropped: list = []
    payload = {"problems": [{"topic": p.get("topic"), "from": p.get("start_seg"), "to": p.get("end_seg")} for p in problems],
               "gaps": [{"skill": " / ".join(x["title"] for x in g["names"]) if g.get("names") else g.get("title"), "mistake": g.get("mistake")} for g in gaps],
               "homework": [{"task": t.get("task"), "due": t.get("due"), "seg": t.get("seg")} for t in homework]}
    out = await llm(None, model=model, feature="topi2_minutes", system=SYSTEM, temperature=0.2,
                    prompt=f"{json.dumps(payload, ensure_ascii=False)}\n\nĐoạn:\n{seg_json}")
    if not isinstance(out, dict) or not str(out.get("summary") or "").strip():
        return None, [{"step": "S5", "label": "minutes", "reason": "empty"}]
    sections = [{"title": " ".join(str(s.get("title") or "").split()), "details": _texts(s.get("details"), MAX_DETAILS)}
                for s in out.get("sections") or [] if isinstance(s, dict)]
    return {"summary": tidy(" ".join(str(out["summary"]).split())),
            "sections": [s for s in sections if s["title"] or s["details"]][:MAX_SECTIONS],
            "strengths": _cited(out.get("strengths"), segments, "student", MAX_STRENGTHS, "strengths", dropped),
            "tutorComments": _cited(out.get("tutorComments"), segments, "tutor", MAX_COMMENTS, "tutorComments", dropped),
            "decisions": _cited(out.get("decisions"), segments, None, MAX_DECISIONS, "decisions", dropped),
            "keyPoints": _texts(out.get("keyPoints"), MAX_KEY_POINTS)}, dropped
