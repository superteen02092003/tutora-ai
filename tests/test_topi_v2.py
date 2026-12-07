"""Topi v2: code checks between the four steps, with a fake model (no network)."""
import asyncio

from app.services.topi import v2

SEGS = [
    {"start": 0, "speaker": "tutor", "text": "bài một tính tỉ số am trên ab"},          # 0
    {"start": 5, "speaker": "student", "text": "am trên ac"},                             # 1 wrong
    {"start": 9, "speaker": "tutor", "text": "không phải ac mà là ab"},                   # 2 correction
    {"start": 14, "speaker": "tutor", "text": "bài hai cho mn song song bc"},             # 3
    {"start": 18, "speaker": "student", "text": "mn trên ac"},                            # 4 wrong again
    {"start": 22, "speaker": "tutor", "text": "sáu mươi chia mười lăm bằng năm"},         # 5 tutor error
    {"start": 30, "speaker": "student", "text": "[KHÔNG RÕ] am trên"},                    # 6 unclear
]


def fake(answers):
    async def llm(client, *, feature, **_):
        return answers[feature]
    return llm


S1 = {"problems": [{"id": "X1", "start_seg": 0, "end_seg": 2, "phase": "practise", "topic": "tỉ số", "skill_node": "H8.03",
                    "learnt": "before", "learnt_seg": 2, "learnt_quote": "câu không có"},
                   {"id": "X2", "start_seg": 3, "end_seg": 6, "phase": "practise", "topic": "hệ quả", "skill_node": "H8.03",
                    "learnt": "unknown"},
                   {"id": "X9", "start_seg": 5, "end_seg": 99, "phase": "practise"}],
      "homework_tasks": [], "lesson_end_seg": 6}


def test_s1_drops_bad_spans_and_unproven_learnt():
    m, dropped = asyncio.run(v2.s1(fake({"topi2_map": S1}), "m", SEGS, 8))
    assert [p["id"] for p in m["problems"]] == ["P1-X1", "P1-X2"]
    assert m["problems"][0]["learnt"] == "unknown"  # learnt_quote not in segment 2
    assert {d["reason"] for d in dropped} == {"bad_seg", "quote_not_in_segment"}


def test_s2_keeps_checked_moves_only_and_marks_unclear_and_tutor_errors():
    probs = [{"id": "P1-X2", "start_seg": 3, "end_seg": 6, "topic": "hệ quả", "phase": "practise"}]
    ans = {"topi2_chain": {"chain": [
        {"seg": 4, "actor": "pupil", "move": "attempt", "quote": "mn trên ac", "correct": False, "what_wrong": "sai cạnh", "skill_node": "H8.03"},
        {"seg": 5, "actor": "pupil", "move": "attempt", "quote": "sáu mươi chia", "correct": False},       # tutor's line as pupil
        {"seg": 6, "actor": "pupil", "move": "attempt", "quote": "am trên", "correct": False},             # unclear
        {"seg": 4, "actor": "pupil", "move": "attempt", "quote": "không có câu này", "correct": False}],
        "tutor_errors": [{"seg": 5, "quote": "chia mười lăm bằng năm", "what": "60:15=4", "right": "4"}], "unclear": []}}
    chains, dropped = asyncio.run(v2.s2(fake(ans), "m", SEGS, 8, probs))
    c = chains["P1-X2"]["chain"]
    assert [m["seg"] for m in c] == [4, 6] and c[1]["correct"] is None and c[1]["unclear"]
    assert len(chains["P1-X2"]["tutor_errors"]) == 1 and len(dropped) == 2


def _chains():
    return {"P1-X1": {"chain": [{"seg": 1, "actor": "pupil", "move": "attempt", "quote": "am trên ac", "correct": False, "skill_node": "H8.03"},
                                {"seg": 2, "actor": "tutor", "move": "correction", "quote": "không phải ac mà là ab"}], "tutor_errors": []},
            "P1-X2": {"chain": [{"seg": 4, "actor": "pupil", "move": "attempt", "quote": "mn trên ac", "correct": False, "skill_node": "H8.03"},
                                {"seg": 6, "actor": "pupil", "move": "attempt", "quote": "am trên", "correct": None, "unclear": True}],
                      "tutor_errors": [{"seg": 5, "quote": "chia mười lăm bằng năm", "what": "60:15=4", "right": "4"}]}}


PROBS = [{"id": "P1-X1", "phase": "practise", "learnt": "before", "topic": "tỉ số", "start_seg": 0, "end_seg": 2},
         {"id": "P1-X2", "phase": "practise", "learnt": "unknown", "topic": "hệ quả", "start_seg": 3, "end_seg": 6}]


def test_s3_keeps_only_wrong_pupil_refs_and_rank_makes_a_two_problem_gap_the_focus():
    ans = {"topi2_synth": {"misunderstandings": [
        {"what": "ghép sai cạnh tương ứng", "skill_node": "H8.03", "refs": ["P1-X1#0", "P1-X2#0", "P1-X2#1", "P1-X1#1", "ZZ#0"],
         "progress_later": False, "progress_ref": ""},
        {"what": "chỉ có câu không rõ", "skill_node": "H8.04", "refs": ["P1-X2#1"]}], "habits": [], "slips": []}}
    synth, dropped = asyncio.run(v2.s3(fake(ans), "m", PROBS, _chains()))
    assert [m["refs"] for m in synth["misunderstandings"]] == [["P1-X1#0", "P1-X2#0"]]
    assert len(dropped) == 1
    gaps = v2.rank(synth, _chains(), SEGS, 8)
    assert (gaps[0]["node"], gaps[0]["confidence"], gaps[0]["role"]) == ("H8.03", "high", "focus")
    assert [m["t"] for m in gaps[0]["moments"]] == ["0:00:05", "0:00:18"]


def test_s3_ignores_errors_while_a_skill_is_taught_today():
    probs = [dict(PROBS[0], phase="teach", learnt="today"), PROBS[1]]
    ans = {"topi2_synth": {"misunderstandings": [{"what": "x", "skill_node": "H8.03", "refs": ["P1-X1#0", "P1-X2#0"]}]}}
    synth, _ = asyncio.run(v2.s3(fake(ans), "m", probs, _chains()))
    assert synth["misunderstandings"][0]["problems"] == ["P1-X2"]
    assert v2.rank(synth, _chains(), SEGS, 8)[0]["confidence"] == "medium"


def test_s4_tip_must_sit_on_a_candidate_moment_and_text_has_no_ids():
    gaps = [{"node": "H8.03", "title": "Thalès", "mistake": "ghép sai cạnh", "role": "focus", "confidence": "high"}]
    ans = {"topi2_write": {"zalo": {"content": "Con học Ta-lét.", "homework": "x", "notes": "Con cần ưu tiên G1: ghép cạnh."},
                           "tips": {"did_well": {"text": "Bạn sửa ngay", "seg": 2}, "try_next": {"text": "Kiểm tra phép chia", "seg": 99}},
                           "check": [{"say": "Hỏi: 6*2", "problem": "6*2", "answer": "12"}, {"say": "Hỏi", "problem": "6*2", "answer": "13"}]}}
    out, dropped = asyncio.run(v2.s4(fake(ans), "m", PROBS, gaps, {"habits": []}, _chains(), [], SEGS))
    assert list(out["tips"]) == ["did_well"] and out["tips"]["did_well"]["quote"] == "không phải ac mà là ab"
    assert "G1" not in out["zalo"]["notes"] and out["zalo"]["homework"].startswith("Bản ghi chưa ghi nhận")
    assert [c["answer"] for c in out["check"]] == ["12"]
    assert dropped == [{"step": "S4", "label": "tips.try_next", "reason": "seg_not_a_candidate_moment"}]
