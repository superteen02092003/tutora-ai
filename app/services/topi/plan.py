"""B6 — kế hoạch 15 phút đầu buổi sau (trang T9 "Before the lesson").

Thứ tự lỗ hổng do CODE xếp (tất định); mô hình chỉ viết câu hỏi và bài; mọi đáp án được
SymPy kiểm, câu nào sai bị bỏ. Bốn bước cố định: Check, Homework, Memory, Warm-up.
"""
import json
from typing import Any, Optional

from . import mathcheck, skill_map
from .checker import homework_tasks_of
from .llm import generate_json

STEP_MINUTES = {"check": 3, "homework": 5, "memory": 3, "warmup": 4}
MAX_TASKS = 40  # chặn prompt quá dài ở buổi rất nhiều bài; trích dẫn bài thường < 60 ký tự

SYSTEM = """Bạn soạn 15 phút đầu buổi học toán cho gia sư. Đầu vào: lỗ hổng trọng tâm (nút kỹ năng, lỗi sai, cách đúng), nội dung buổi vừa học, lớp.

Trả JSON:
{"check": [{"say": "câu gia sư nói, bắt đầu bằng 'Hỏi:'", "problem": "biểu thức SymPy", "answer": "biểu thức SymPy"}],
 "memory": [{"say": "...", "problem": "...", "answer": "..."}],
 "warmup": [{"say": "...", "problem": "...", "answer": "..."}]}

QUY TẮC:
- check: ĐÚNG 2 bài MỚI cho lỗ hổng trọng tâm, khác bài trong buổi vừa rồi, vừa sức lớp đó. Học sinh tự làm, không gợi ý.
- memory: 1–2 câu nhắc lại kiến thức buổi vừa học, gấp vở.
- warmup: ĐÚNG 1 bài ngắn trộn dạng, làm trong 4 phút.
- "say" là tiếng Việt, ngắn, bắt đầu bằng "Hỏi:". Mỗi câu hỏi một bài, không gộp bằng dấu phẩy.
- problem/answer viết bằng cú pháp SymPy: nhân dùng *, luỹ thừa dùng **, biến là chữ thường. Biểu thức thì answer là dạng rút gọn; phương trình "lhs = rhs" thì answer dạng "x = 3".
- Xưng hô: gọi gia sư là "bạn", học sinh là "bé" trong lời dặn gia sư; lời gia sư nói với bé (sau "Hỏi:") xưng "em". Không dùng "thầy", "cô", "con", "học sinh" hay tên riêng.
- Không markdown."""


def rank_gaps(evidence: dict[str, Any], states: list[dict[str, Any]],
              raised: frozenset[str] | set[str] = frozenset(),
              observations: list[dict[str, Any]] | None = None,
              grade: Optional[int] = None) -> list[dict[str, Any]]:
    """Lỗ hổng = kỹ năng có bằng chứng sai: lỗi trong buổi này, đã sai ở buổi trước,
    hoặc đang ở mức to_do. Kỹ năng "improving" chưa từng sai không phải lỗ hổng: nó
    chỉ chưa đủ buổi để lên standard (luật buổi đầu). `raised`: nút vừa lên standard
    hoặc mastered ở chính buổi này, không đưa vào kế hoạch.

    Buổi 28/10 (học sinh lớp 10): 15 kỹ năng ôn lớp 3–8, 0 lần sai, từng làm danh
    sách "Cần luyện tập" tăng từ 5 lên 22.

    `observations` (levels.apply của buổi này): bài làm sai, hoặc chỉ làm được nhờ gợi ý,
    cũng là bằng chứng lỗ hổng (analysis-method bước 5). Luna gắn gần hết sự kiện của học
    sinh là "response", rất ít "error", nên chỉ đếm "error" thì buổi đầu gần như không có
    lỗ hổng: 7 buổi ngày 2026-12-02, Topi 4 trên 44 nút Opus tìm ra; tính cả sai và gợi ý
    thì 20 (toptutor-main, run 2026-12-02)."""
    nodes = skill_map.by_id()
    events = evidence.get("pupil_events") or []
    fixes = [e.get("seg") for e in events
             if e.get("type") == "self_correction" and isinstance(e.get("seg"), int)]
    # j. Kỹ năng gia sư DẠY MỚI trong buổi (taught_today, câu giảng đã kiểm): bé cần gợi ý khi đang học là
    # bình thường, không phải lỗ hổng. Chỉ lần sai SAU câu giảng mới được đếm; cần gợi ý thì không đếm.
    # Run 2026-12-07 (Khanh phán): trọng tâm sai ở 3/4 buổi đều là chủ đề chính đang được dạy (N9.15, H8.03, H5.02).
    taught = {t["node"]: t["seg"] for t in evidence.get("taught_today") or []
              if isinstance(t, dict) and t.get("node") in nodes and isinstance(t.get("seg"), int)}

    def after_teaching(node: str, seg: Any) -> bool:
        return node not in taught or (isinstance(seg, int) and seg > taught[node])

    errors: dict[str, list[dict]] = {}
    for ev in events:
        if ev.get("type") == "error" and ev.get("skill_node") in nodes and after_teaching(ev["skill_node"], ev.get("seg")):
            errors.setdefault(ev["skill_node"], []).append(ev)
    state = {s["node"]: s for s in states}
    # g. Bài làm sai / cần gợi ý chỉ là lỗ hổng khi có KHOẢNH KHẮC SAI của đúng kỹ năng đó: kỹ năng chính
    # của bài (không phải kỹ năng phụ "also") và trong bài có câu bé trả lời chưa đúng, lời gia sư chỉ lỗi,
    # hoặc mô tả lỗi đã kiểm. Run 2026-12-07 (Khanh phán): kỹ năng phụ 0 thật / 6; suy từ cả bài 3 thật / 7.
    struggled: dict[str, list[dict]] = {}
    for o in observations or []:
        # k. Chỉ lời gia sư ("sai rồi") mà không có lời bé hay mô tả lỗi đã kiểm thì không biết bé sai gì:
        # không phải lỗ hổng toán (Khanh, 2026-12-08, H9M N8.08: "không đề cập sai cái gì thì sao gọi là lỗ hổng").
        if (o.get("outcome") in ("wrong", "hint") and o.get("node") in nodes and o.get("source") != "also"
                and moment(evidence, [o]).get("quote_by") in ("pupil", "lesson")):
            if o["node"] in taught and (o.get("outcome") == "hint"
                                        or not after_teaching(o["node"], moment(evidence, [o]).get("seg"))):
                continue
            struggled.setdefault(o["node"], []).append(o)

    def past_wrong(node: str) -> int:
        return len({o.get("lesson_date") for o in (state.get(node, {}).get("observations") or [])
                    if o.get("outcome") == "wrong"})

    def seen(node: str) -> int:
        return past_wrong(node) + (1 if node in errors or node in struggled else 0)

    candidates = set(errors) | set(struggled) | {
        n for n, s in state.items() if n in nodes and (
            s.get("level") == "to_do" or (s.get("level") == "improving" and past_wrong(n) > 0))}
    candidates -= set(raised)
    topic = {ex.get("skill_node") for ex in evidence.get("exercises") or [] if ex.get("skill_node")}

    def fixed_alone(ev: dict) -> bool:
        # Bé tự sửa ngay (hoặc sửa được khi gia sư vừa chỉ ra) trong 2 đoạn sau lỗi.
        s = ev.get("seg")
        return isinstance(s, int) and any(s <= f <= s + 2 for f in fixes)

    gap_nodes = {n for n in candidates if state.get(n, {}).get("level", "to_do") in ("to_do", "improving")}
    rows = []
    for n in candidates:
        wrong_now = n in errors or any(o.get("outcome") == "wrong" for o in struggled.get(n, []))
        if n not in gap_nodes and not wrong_now:
            continue
        basics_ok = not any(p in gap_nodes for p in nodes[n].get("needs", []))
        # Lần sai trong buổi: sự kiện "error" của bé, cộng bài làm sai (quan sát "wrong") chưa có
        # sự kiện lỗi nào; bài chỉ cần gợi ý không tính là lần sai, nên chỉ có gợi ý thì "low" (watch).
        now = list(errors.get(n) or [])
        seen_ex = {e.get("exercise_id") for e in now if e.get("exercise_id")}
        now += [{"exercise_id": o.get("exercise_id"), "seg": o.get("seg")} for o in struggled.get(n, [])
                if o.get("outcome") == "wrong" and o.get("exercise_id") not in seen_ex]
        last = (errors.get(n) or [{}])[-1]
        if not errors.get(n):
            last = moment(evidence, struggled.get(n, []))
        wrong, right = (last.get("wrong") or ""), (last.get("right") or "")
        if mathcheck.identity_holds(right) is not True or mathcheck.identity_holds(wrong) is not False:
            wrong, right = "", ""  # không chứng minh được bằng SymPy -> không hiện
        problems_now = len({e.get("exercise_id") or f"seg{e.get('seg')}" for e in now})
        concept = any(e.get("error_type") in CONCEPT_ERRORS for e in now)
        far = isinstance(grade, int) and isinstance(nodes[n].get("grade"), int) and nodes[n]["grade"] <= grade - FAR_BELOW
        rows.append({"node": n, "title": nodes[n]["name_vi"], "wrong": wrong, "right": right,
                     "mistake": last.get("mistake") or "", "in_topic": n in topic, "far_below": far,
                     "taught_today": n in taught,
                     "seen_in_lessons": seen(n), "basics_ok": basics_ok,
                     "level": state.get(n, {}).get("level", "to_do"), "quote": last.get("quote", ""), "seg": last.get("seg"),
                     "quote_by": last.get("quote_by") or ("pupil" if errors.get(n) else ""),
                     "confidence": _one_off_slip(_confidence(now, past_wrong(n), fixed_alone), now, past_wrong(n)),
                     "errors_now": problems_now, "concept": concept})
    # h. Mức quan trọng: cùng độ tin cậy thì chủ đề của buổi và kỹ năng gốc gần (1–2 lớp dưới) đứng trước
    # kỹ năng lớp dưới xa; kỹ năng lớp dưới xa (từ FAR_BELOW lớp trở xuống) không bao giờ là trọng tâm.
    # Run 2026-12-07 (Khanh): tính nhẩm ở lớp 9 "không phải lỗ hổng chí mạng vì lớp 9 đã được bấm máy
    # tính"; trọng tâm U29 lớp 5 là H3.02 (lớp 3), Khanh phán không có.
    rows.sort(key=lambda r: (not r["basics_ok"], -CONFIDENCE_ORDER[r["confidence"]], r["far_below"], not r["in_topic"],
                             not r["right"], not r["concept"], -r["errors_now"], -r["seen_in_lessons"], r["node"]))
    focus_taken = False
    for i, r in enumerate(rows):
        r["rank"] = i + 1
        if r["confidence"] == "low":
            r["role"] = "watch"  # lỗi một lần / tự sửa: chỉ theo dõi, không bao giờ thành trọng tâm
        elif (not focus_taken and not r["far_below"] and (r["right"] or r["confidence"] == "high")
              and not (r["taught_today"] and r["confidence"] != "high")):
            r["role"] = "focus"
            focus_taken = True
        else:
            r["role"] = "next"
    return rows


# Khoảnh khắc làm bằng chứng cho lỗ hổng không có sự kiện lỗi: câu của BÉ hoặc lời gia sư chỉ lỗi /
# gợi ý trong bài đó, không phải đề bài. Run 2026-12-07 (toptutor-main): 15 trên 23 lỗ hổng trích
# đề bài ("CÂU BA NÀY"), gia sư không biết bé sai ở đâu.
PUPIL_MOMENT = ("response",)  # quality partial | none
TUTOR_MOMENT = ("error_pointed", "gives_answer", "self_answered", "error_resolved_by_tutor")


def moment(evidence: dict[str, Any], obs: list[dict[str, Any]]) -> dict[str, Any]:
    """Câu bằng chứng của một lỗ hổng lấy từ bài làm sai / cần gợi ý: ưu tiên mô tả lỗi đã kiểm của bài
    (mistake, mistake_quote), rồi câu trả lời chưa đúng của bé, rồi lời gia sư chỉ lỗi hoặc đưa đáp án,
    trong đúng bài đó. Không có thì để trống (không trích đề)."""
    ex_ids = [o.get("exercise_id") for o in obs if o.get("exercise_id")]
    for ex in reversed(evidence.get("exercises") or []):
        if ex.get("id") in ex_ids and ex.get("mistake") and ex.get("mistake_quote"):
            return {"quote": ex["mistake_quote"], "seg": ex.get("mistake_seg"), "quote_by": "lesson",
                    "mistake": ex["mistake"]}
    pupil = [e for e in evidence.get("pupil_events") or []
             if e.get("exercise_id") in ex_ids and e.get("type") in PUPIL_MOMENT and e.get("quality") in ("partial", "none")]
    tutor = [e for e in evidence.get("tutor_events") or []
             if e.get("exercise_id") in ex_ids and e.get("type") in TUTOR_MOMENT]
    for found, who in ((pupil, "pupil"), (tutor, "tutor")):
        if found:
            e = found[-1]
            return {"quote": e.get("quote", ""), "seg": e.get("seg"), "quote_by": who}
    return {"quote": "", "seg": (obs[-1].get("seg") if obs else None), "quote_by": ""}


FAR_BELOW = 3  # lớp của bé trừ lớp của kỹ năng từ chừng này trở lên: kỹ năng lớp dưới xa


# Lỗi hiểu sai (khái niệm, cách làm) xếp trên lỗi sơ suất khi cùng độ tin cậy.
CONCEPT_ERRORS = frozenset({"concept", "method"})
CONFIDENCE_ORDER = {"high": 2, "medium": 1, "low": 0}


SLIP_TYPES = frozenset({"calculation", "slip", "sign_or_bracket", "notation"})


def _one_off_slip(confidence: str, now: list[dict[str, Any]], past_wrong: int) -> str:
    """Một lần sơ suất (tính nhầm, dấu, ký hiệu) ở một bài, chưa từng sai trước đó, chỉ là "low":
    theo dõi, không bao giờ thành trọng tâm. Run 2026-12-07 (toptutor-main): trọng tâm của 3 trên 5
    buổi là một phép tính nhầm, như "4 × 2 = 9" ở học sinh lớp 9 (SLIP-AS-GAP)."""
    problems = {e.get("exercise_id") or f"seg{e.get('seg')}" for e in now}
    if (confidence == "medium" and past_wrong == 0 and len(problems) <= 1 and now
            and all(e.get("error_type") in SLIP_TYPES for e in now)):
        return "low"
    return confidence


def _confidence(now: list[dict[str, Any]], past_wrong: int, fixed_alone) -> str:
    """Độ tin cậy của một lỗ hổng kỹ năng toán (07 scoring-model, mục 2):
    high   = sai ở ≥ 2 bài khác nhau trong buổi, hoặc sai ở buổi này và một buổi trước;
             hoặc đã sai ở ≥ 2 buổi trước;
    medium = 1 lần sai bé không tự sửa được, cùng lỗi hai lần trong một bài, hoặc sai ở đúng một buổi trước;
    low    = 1 lỗi bé tự sửa (watch), hoặc không có lần sai nào."""
    real = [e for e in now if not fixed_alone(e)]
    problems = {e.get("exercise_id") or f"seg{e.get('seg')}" for e in now}
    if len(problems) >= 2 or (now and past_wrong >= 1) or past_wrong >= 2:
        return "high"
    if real or len(now) >= 2 or past_wrong == 1:
        return "medium"
    return "low"


def _verified(asks: Any) -> list[dict[str, Any]]:
    out = []
    for a in asks if isinstance(asks, list) else []:
        ok = mathcheck.verify(a.get("problem"), a.get("answer"))
        if ok:
            out.append({"say": a.get("say", ""), "problem": a["problem"], "answer": a["answer"], "verified": True})
    return out


async def build(client, *, model: str, evidence: dict[str, Any], states: list[dict[str, Any]],
                grade: Optional[int], last_homework: Optional[str],
                raised: frozenset[str] | set[str] = frozenset(),
                observations: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    gaps = rank_gaps(evidence, states, raised, observations, grade)
    focus = next((g for g in gaps if g["role"] == "focus"), None)
    # Mọi bài trong buổi, không chỉ 8 bài đầu (L3: 21 bài, dạng cuối buổi bị bỏ); bỏ trùng.
    topics = list(dict.fromkeys(q for ex in (evidence.get("exercises") or []) if (q := ex.get("quote"))))[:MAX_TASKS]
    steps: list[dict[str, Any]] = []
    warnings: list[str] = []
    if focus:
        raw = await generate_json(client, model=model, feature="topi_plan", system=SYSTEM, temperature=0.4,
                                  prompt=json.dumps({"grade": grade, "focus": focus, "lesson_tasks": topics}, ensure_ascii=False))
        check, memory, warmup = _verified(raw.get("check")), _verified(raw.get("memory")), _verified(raw.get("warmup"))
        if len(check) < 2:
            warnings.append("check_incomplete")
        steps.append({"name": "check", "minutes": STEP_MINUTES["check"], "asks": check[:2]})
    else:
        memory, warmup = [], []
    tasks = homework_tasks_of(evidence)
    hw = "; ".join(t["quote"] for t in tasks) or last_homework or ""
    pupil = "bé" if isinstance(grade, int) and grade <= 5 else "em"
    steps.append({"name": "homework", "minutes": STEP_MINUTES["homework"],
                  "asks": [{"say": f"Chữa những bài về nhà {pupil} làm sai.", "problem": None, "answer": None,
                            "verified": None, "homework_quote": hw}] if hw else []})
    steps.append({"name": "memory", "minutes": STEP_MINUTES["memory"], "asks": memory[:2]})
    steps.append({"name": "warmup", "minutes": STEP_MINUTES["warmup"], "asks": warmup[:1]})
    # k. Lỗ hổng "theo dõi" (một lần, độ tin cậy thấp) không hiện cho gia sư: giữ riêng để theo dõi qua các buổi.
    # Run 2026-12-08: mọi lỗ hổng sai Khanh phán đều là "tiếp theo" hoặc "theo dõi", 0/3 lỗ hổng "theo dõi" thật.
    return {"gaps": [g for g in gaps if g["role"] != "watch"], "watch": [g for g in gaps if g["role"] == "watch"],
            "steps": steps, "warnings": warnings}
