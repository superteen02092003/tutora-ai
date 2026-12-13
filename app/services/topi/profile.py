"""Hồ sơ học sinh qua nhiều buổi, do code tính từ kết quả Topi v2 của từng buổi.

Ba lớp (toptutor-main, 2026-12-11): kết quả Topi mỗi buổi (không sửa) + sự kiện sửa của
gia sư → hồ sơ, tính lại bất cứ lúc nào. Cùng quy tắc với
toptutor-main/40-processes/10-session-analysis/02-tools/build_pupil_profile.py.

Đếm:
- lỗi = `correct is False`; `partial` (câu bị cắt, chưa nói xong) đếm riêng là chưa trọn;
- tự làm đúng = đúng và `help` rỗng/"none"; chỉ câu từ 3 từ trở lên là bằng chứng rõ;
- một lượt nói (segment) thuộc một kỹ năng: kỹ năng của bài đang làm thắng.

Trạng thái (quy tắc chặt, không để tiến bộ giả tới phụ huynh — D2):
improving · not_yet · once · no_errors · unclear.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

SOLO = {"none", ""}
MIN_SOLO_WORDS = 3


def clock(sec: float | None) -> str | None:
    if sec is None:
        return None
    s = int(sec)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def norm(s: str) -> str:
    s = unicodedata.normalize("NFC", s or "").lower()
    return re.sub(r"[^\w]+", " ", s).strip()


def words(s: str) -> int:
    return len(norm(s).split())


def quote_ok(segs: list[dict], seg: int | None, quote: str, span: int = 3) -> bool:
    q = norm(quote)
    if not q or seg is None:
        return False
    lo, hi = max(0, seg - span), min(len(segs), seg + span + 1)
    return q in norm(" ".join(s.get("text", "") for s in segs[lo:hi]))


def tutor_before(segs: list[dict], seg: int | None, back: int = 4) -> str | None:
    if not isinstance(seg, int):
        return None
    for s in reversed(segs[max(0, seg - back):seg]):
        if s.get("speaker") == "tutor" and s.get("text", "").strip():
            return s["text"].strip()[:160]
    return None


def lesson_facts(topi: dict, segs: list[dict]) -> dict[str, dict]:
    facts: dict[str, dict] = {}

    def f(node: str) -> dict:
        return facts.setdefault(node, {
            "answers": 0, "solo_right": 0, "solo_strong": 0, "errors": 0, "unfinished": 0,
            "role": None, "topi_level": None, "mistake": None, "error_moments": [], "solo_moments": []})

    def moment(step: dict) -> dict:
        seg = step.get("seg")
        start = segs[seg]["start"] if isinstance(seg, int) and 0 <= seg < len(segs) else None
        return {"seg": seg, "t": clock(start), "quote": step.get("quote", ""),
                "what_wrong": step.get("what_wrong") or None,
                "quote_ok": quote_ok(segs, seg, step.get("quote", "")),
                "tutor_before": tutor_before(segs, seg)}

    problem_skill = {p.get("id"): p.get("skill_node") for p in (topi.get("map") or {}).get("problems", [])}
    best: dict[int, tuple[tuple[int, str], dict]] = {}
    for pid, chain in sorted((topi.get("chains") or {}).items()):
        for s in chain.get("chain", []):
            node = s.get("skill_node")
            if not node or s.get("actor") != "pupil" or s.get("move") not in {"answer", "attempt"}:
                continue
            if s.get("correct") is None or not isinstance(s.get("seg"), int):
                continue
            pref = (0 if node == problem_skill.get(pid) else 1, pid)
            if s["seg"] not in best or pref < best[s["seg"]][0]:
                best[s["seg"]] = (pref, s)

    for _, s in sorted(best.values(), key=lambda v: v[1]["seg"]):
        c, help_ = s.get("correct"), (s.get("help") or "")
        x = f(s["skill_node"])
        x["answers"] += 1
        if c is True and help_ in SOLO:
            x["solo_right"] += 1
            if words(s.get("quote", "")) >= MIN_SOLO_WORDS:
                x["solo_strong"] += 1
                x["solo_moments"].append(moment(s))
        elif c is False:
            x["errors"] += 1
            x["error_moments"].append(moment(s))
        elif c == "partial":
            x["unfinished"] += 1

    plan = topi.get("plan") or {}
    for g in (plan.get("gaps") or []) + (plan.get("watch") or []):
        node = g.get("node")
        if not node:
            continue
        x = f(node)
        x["role"] = x["role"] or g.get("role") or "watch"
        x["topi_level"] = g.get("level")
        x["mistake"] = g.get("mistake")
    for x in facts.values():
        x["error_moments"] = x["error_moments"][:2]
        x["solo_moments"] = x["solo_moments"][-1:]
    return facts


def status(timeline: list[dict]) -> str:
    seen = [e for e in timeline if e["answers"] or e["role"]]
    if not seen:
        return "unclear"
    last, before = seen[-1], seen[:-1]
    erred_before = any(e["errors"] for e in before) or any(e["role"] for e in before)
    if last["errors"] == 0 and last["solo_strong"] > 0 and erred_before:
        return "improving"
    if last["errors"] and any(e["errors"] for e in before):
        return "not_yet"
    if sum(1 for e in seen if e["errors"]) == 1:
        return "once"
    if (not any(e["errors"] for e in seen) and not any(e["role"] for e in seen)
            and any(e["solo_strong"] for e in seen)):
        return "no_errors"
    return "unclear"


def build(student_id: str, lessons: list[dict], corrections: list[dict] | None = None,
          titles: dict[str, str] | None = None) -> dict[str, Any]:
    """lessons: [{lesson_id, date, duration_sec?, topi: kết quả v2, segments: [...]}], theo ngày."""
    lessons = sorted(lessons, key=lambda x: x.get("date") or "")
    per = {L["lesson_id"]: lesson_facts(L.get("topi") or {}, L.get("segments") or []) for L in lessons}
    nodes = sorted({n for f in per.values() for n in f})
    profile: dict[str, Any] = {
        "pupil_id": student_id,
        "lessons": [{"lesson": L["lesson_id"], "date": L.get("date"),
                     "minutes": round((L.get("duration_sec") or 0) / 60)} for L in lessons],
        "skills": {},
    }
    for n in nodes:
        timeline = [{"lesson": L["lesson_id"], "date": L.get("date"), "source": "topi", **per[L["lesson_id"]][n]}
                    for L in lessons if n in per[L["lesson_id"]]]
        profile["skills"][n] = {"title": (titles or {}).get(n), "status": None,
                                "timeline": timeline, "corrections": []}
    for ev in corrections or []:
        sk = profile["skills"].setdefault(ev["skill"], {"title": (titles or {}).get(ev["skill"]),
                                                        "status": None, "timeline": [], "corrections": []})
        sk["corrections"].append(ev)
        for e in sk["timeline"]:
            if e["lesson"] == ev.get("lesson"):
                if ev.get("kind") == "not_a_gap":
                    e["errors"], e["role"], e["error_moments"] = 0, None, []
                elif ev.get("kind") == "add_gap":
                    e["errors"] = max(1, e["errors"])
                    e["role"] = e["role"] or "focus"
                e["source"] = "tutor"
    for sk in profile["skills"].values():
        sk["status"] = status(sk["timeline"])
    return profile
