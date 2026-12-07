"""B4 — luật mức kỹ năng, tất định (toptutor-main/60-output/specs/skills-detector.md).

Quyết định 2026-11-11: một sao cho MỖI lần lên một mức (to_do -> improving -> standard
-> mastered, tối đa 3); mức lúc thấy lần đầu không có sao.
"""
from datetime import date
from typing import Any, Optional

from . import skill_map

ORDER = ["to_do", "improving", "standard", "mastered"]
MASTERED_AFTER_DAYS = 21  # "ít nhất 3 tuần"; bằng chứng nghiêng về ~4 tuần
STANDARD_ALONE = 2        # 2 bài mới tự làm đúng, không gợi ý
# Kỹ năng thấp hơn lớp của học sinh từ chừng này lớp trở xuống chỉ được ghi khi làm SAI:
# học sinh lớp 10 cộng phân số trong lúc giải bài lượng giác không phải là "Tiến bộ"
# ở kỹ năng lớp 4 (test trên điện thoại 2026-11-18: 15/25 kỹ năng của một học sinh
# lớp 10 là kỹ năng lớp 3–8 ở mức Tiến bộ).
LOWER_GRADE_GAP = 2


def keep_observation(node: str, outcome: str, grade: Optional[int]) -> bool:
    """Bỏ quan sát đúng / có gợi ý / chưa xong ở kỹ năng lớp dưới xa; giữ mọi lần sai
    (lỗ hổng lớp dưới vẫn phải truy được)."""
    if not grade or outcome == "wrong":
        return True
    n = skill_map.by_id().get(node)
    return n is None or n["grade"] > grade - LOWER_GRADE_GAP


def _d(s: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(s[:10]) if s else None
    except ValueError:
        return None


def first_level(obs: list[str]) -> str:
    """Mức lúc mới thấy kỹ năng (không sao). Thận trọng: chưa bao giờ lên standard ngay
    buổi đầu, vì standard cần buổi SAU."""
    if not obs:
        return "to_do"
    wrong = obs.count("wrong")
    good = obs.count("alone") + obs.count("hint")
    if wrong >= good:
        return "to_do"
    return "improving"


def next_level(
    current: str,
    lesson_obs: list[str],
    *,
    lesson_date: str,
    first_seen: Optional[str],
    standard_since: Optional[str],
) -> tuple[str, str]:
    """Trả (mức mới, mã luật). Mỗi buổi lên tối đa 1 mức; xuống tối đa 1 mức."""
    today = _d(lesson_date)
    alone = lesson_obs.count("alone")
    hint = lesson_obs.count("hint")
    wrong = lesson_obs.count("wrong")
    later_lesson = first_seen is None or (_d(first_seen) is not None and today is not None and today > _d(first_seen))

    if current in ("standard", "mastered") and wrong > 0 and alone == 0:
        return ORDER[ORDER.index(current) - 1], "R-down"
    if current == "to_do" and (alone > 0 or hint > 0) and alone + hint > wrong:
        return "improving", "R-improving"
    # Spec: "ít nhất 2 bài mới tự làm đúng, không gợi ý, ở buổi sau" — không đòi 0 lỗi.
    # Một lỗi lẻ (buổi 28/10: quên so một đỉnh, tự nhận ra) không chặn; lỗi nhiều
    # hơn bài tự làm đúng thì vẫn chặn, cùng ý với "đa số sai" ở mức to_do.
    if current == "improving" and alone >= STANDARD_ALONE and alone > wrong and later_lesson:
        return "standard", "R-standard"
    if current == "standard" and alone >= 1 and wrong == 0:
        since = _d(standard_since)
        if since and today and (today - since).days >= MASTERED_AFTER_DAYS:
            return "mastered", "R-mastered"
    return current, ""


def outcome_of(exercise_result: str, had_error: bool) -> str:
    """alone chỉ khi tự làm đúng và không vấp lỗi nào ở nút này; có gợi ý hoặc tự sửa
    sau khi sai -> hint; gia sư giải -> wrong.

    Chưa xong -> unfinished: spec tách "not finished" khỏi "wrong"
    (skills-detector.md, How it works, bước 2). Không tính là đúng, cũng không chặn
    lên mức; lỗi cụ thể trong bài vẫn thành quan sát wrong qua pupil_events.
    Buổi 28/10: hai bài về nhà tự làm đúng + một bài chưa so sánh hết đỉnh từng
    chặn N10.04 lên standard."""
    if exercise_result == "pupil_alone":
        return "hint" if had_error else "alone"
    if exercise_result == "pupil_with_help":
        return "hint"
    if exercise_result == "not_finished":
        return "wrong" if had_error else "unfinished"
    return "wrong"


def apply(evidence: dict[str, Any], states: list[dict[str, Any]], lesson_date: str,
          grade: Optional[int] = None) -> dict[str, Any]:
    """Từ evidence đã kiểm + trạng thái cũ -> observations, proposed_changes, first_seen.
    `grade`: lớp của học sinh; kỹ năng lớp dưới xa chỉ được ghi khi sai (keep_observation)."""
    by_ex_errors: dict[str, set[str]] = {}
    for ev in evidence.get("pupil_events") or []:
        if ev.get("type") == "error" and ev.get("exercise_id"):
            by_ex_errors.setdefault(ev["exercise_id"], set()).add(ev.get("skill_node") or "")

    observations: list[dict[str, Any]] = []
    for ex in evidence.get("exercises") or []:
        node = ex.get("skill_node") or ""
        if not node or ex.get("result") == "set_as_homework":
            continue
        had_error = node in by_ex_errors.get(ex.get("id", ""), set())
        observations.append({
            "node": node, "exercise_id": ex.get("id"),
            "outcome": outcome_of(ex.get("result", ""), had_error),
            "seg": ex.get("start_seg"), "quote": ex.get("quote", ""),
        })
        # Kỹ năng phụ (also_nodes): chỉ những cái có khoảnh khắc riêng (checker đã kiểm), với đoạn và câu
        # của chính nó. Ghi là "also": để theo dõi kỹ năng, KHÔNG thành lỗ hổng (plan.rank_gaps bỏ qua),
        # vì kết quả của cả bài không cho biết bé vướng kỹ năng phụ (run 2026-12-07: 0 thật / 6).
        for other in ex.get("also_nodes") or []:
            o_node = other.get("node") if isinstance(other, dict) else None
            if o_node and o_node not in by_ex_errors.get(ex.get("id", ""), set()):
                observations.append({"node": o_node, "exercise_id": ex.get("id"),
                                     "outcome": outcome_of(ex.get("result", ""), False),
                                     "seg": other.get("seg"), "quote": other.get("quote", ""), "source": "also"})
    # lỗi gắn nút khác nút của bài -> thêm quan sát "wrong" cho nút đó
    for ex_id, nodes in by_ex_errors.items():
        for node in nodes:
            if node and not any(o["node"] == node and o["exercise_id"] == ex_id for o in observations):
                observations.append({"node": node, "exercise_id": ex_id, "outcome": "wrong", "seg": None, "quote": ""})

    observations = [o for o in observations if keep_observation(o["node"], o["outcome"], grade)]

    known = {s["node"]: s for s in states}
    per_node: dict[str, list[str]] = {}
    for o in observations:
        per_node.setdefault(o["node"], []).append(o["outcome"])

    proposed, first_seen = [], []
    for node, obs in per_node.items():
        st = known.get(node)
        if st is None:
            first_seen.append({"node": node, "level": first_level(obs)})
            continue
        new, rule = next_level(st["level"], obs, lesson_date=lesson_date,
                               first_seen=st.get("first_seen"), standard_since=st.get("standard_since"))
        if new != st["level"]:
            up = ORDER.index(new) > ORDER.index(st["level"])
            proposed.append({"node": node, "from": st["level"], "to": new, "star": up, "rule": rule,
                             "evidence_segs": [o["seg"] for o in observations if o["node"] == node and o["seg"] is not None]})
    return {"observations": observations, "proposed_changes": proposed, "first_seen": first_seen}
