"""Topi v2: code checks between the four steps, with a fake model (no network)."""
import asyncio
import json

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


def test_s2_takes_words_and_speaker_from_the_segment_and_marks_unclear():
    probs = [{"id": "P1-X2", "start_seg": 3, "end_seg": 6, "topic": "hệ quả", "phase": "practise"}]
    ans = {"topi2_chain": {"chain": [
        {"seg": 4, "move": "attempt", "correct": False, "what_wrong": "sai cạnh", "skill_node": "H8.03"},
        {"seg": 5, "move": "attempt", "correct": False},          # a tutor segment filed as a pupil attempt
        {"seg": 6, "move": "attempt", "correct": False},          # unclear line
        {"seg": 99, "move": "attempt", "correct": False}],       # outside the problem
        "unclear": []}}
    chains, dropped = asyncio.run(v2.s2(fake(ans), "m", SEGS, 8, probs))
    c = chains["P1-X2"]["chain"]
    assert [(m["seg"], m["actor"], m["quote"]) for m in c] == [(4, "pupil", "mn trên ac"), (6, "pupil", "[KHÔNG RÕ] am trên")]
    assert c[1]["correct"] is None and c[1]["unclear"] and len(dropped) == 2


def test_s2b_keeps_a_tutor_error_only_when_sympy_agrees():
    probs = [{"id": "P1-X2", "start_seg": 3, "end_seg": 6, "topic": "hệ quả", "phase": "practise"}]
    ans = {"topi2_tutor_maths": {"tutor_errors": [
        {"seg": 5, "what": "chấp nhận 60:15 = 5", "right": "4", "claimed": "60/15 = 5", "correct": "60/15 = 4", "sure": True},
        {"seg": 5, "what": "nói 2*4 = 8 là sai", "right": "", "claimed": "2*4 = 8", "correct": "", "sure": True},
        {"seg": 3, "what": "lấy tỉ số diện tích bằng tỉ số cạnh", "right": "bình phương tỉ số", "claimed": "", "correct": "", "sure": True}]}}
    chains = {}
    dropped = asyncio.run(v2.s2b(fake(ans), "m", SEGS, 8, probs, chains))
    errs = chains["P1-X2"]["tutor_errors"]
    assert [(e["seg"], e["verified"]) for e in errs] == [(5, True), (3, False)]
    assert dropped == [{"step": "S2b", "label": "P1-X2.tutor_errors[1]", "reason": "sympy_disagrees"}]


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


def test_s3_keeps_only_lh1_to_lh6_habits_and_never_a_condition():
    """S6-7, decision 2026-12-08 items 4-5: habits are LH1-LH6; attention, memory, mood, ability or a condition is never kept."""
    ans = {"topi2_synth": {"misunderstandings": [], "slips": [], "habits": [
        {"lh": "LH6", "what": "Học sinh Mít hỏi lại khi bí", "refs": ["P1-X1#0"]},
        {"what": "hay hỏi vì sao", "refs": ["P1-X1#0"]},                                  # no LH id
        {"lh": "LH9", "what": "làm bài về nhà", "refs": ["P1-X1#0"]},                       # not LH1-LH6
        {"lh": "LH4", "what": "hay mất tập trung, có vẻ tăng động", "refs": ["P1-X2#0"]},   # a condition
        {"lh": "LH3", "what": "hay quên công thức", "refs": ["P1-X2#0"]}]}}                 # memory
    synth, _ = asyncio.run(v2.s3(fake(ans), "m", PROBS, _chains()))
    assert [h["lh"] for h in synth["habits"]] == ["LH6"]
    for prompt in (v2.S3_SYSTEM, v2.S4_SYSTEM):
        assert "attention, memory, mood, ability or any condition" in prompt
    assert "focus, presentation" not in v2.S3_SYSTEM and "LH6" in v2.S3_SYSTEM


def test_s3_ignores_errors_while_a_skill_is_taught_today():
    probs = [dict(PROBS[0], phase="teach", learnt="today"), PROBS[1]]
    ans = {"topi2_synth": {"misunderstandings": [{"what": "x", "skill_node": "H8.03", "refs": ["P1-X1#0", "P1-X2#0"]}]}}
    synth, _ = asyncio.run(v2.s3(fake(ans), "m", probs, _chains()))
    assert synth["misunderstandings"][0]["problems"] == ["P1-X2"]
    assert v2.rank(synth, _chains(), SEGS, 8)[0]["confidence"] == "low"  # r4: one move in one problem is watch


def test_s4_tip_must_sit_on_a_candidate_moment_and_text_has_no_ids():
    gaps = [{"node": "H8.03", "title": "Thalès", "mistake": "ghép sai cạnh", "role": "focus", "confidence": "high"}]
    ans = {"topi2_write": {"zalo": {"content": "Con học Ta-lét.", "homework": "x", "notes": "Con cần ưu tiên G1: ghép cạnh."},
                           "tips": {"did_well": {"text": "Bạn sửa ngay", "seg": 2}, "try_next": {"text": "Kiểm tra phép chia", "seg": 99}},
                           "check": [{"say": "Hỏi: 6*2", "problem": "6*2", "answer": "12"}, {"say": "Hỏi", "problem": "6*2", "answer": "13"}]}}
    out, dropped = asyncio.run(v2.s4(fake(ans), "m", PROBS, gaps, {"habits": []}, _chains(), [], SEGS))
    assert list(out["tips"]) == ["did_well"] and out["tips"]["did_well"]["quote"] == "không phải ac mà là ab"
    assert "G1" not in out["zalo"]["notes"] and out["zalo"]["homework"] == "Gợi ý luyện thêm: x"
    assert [c["answer"] for c in out["check"]] == ["12"]
    assert {"step": "S4", "label": "tips.try_next", "reason": "seg_not_a_candidate_moment"} in dropped
    assert all(d["reason"] in ("seg_not_a_candidate_moment", "sympy_wrong_answer") for d in dropped)  # r9 logs a wrong check answer


# --- homework nobody set in the recording: Topi suggests the kinds of exercises (decision 2026-12-16)

def _homework(text, gaps, tasks=(), probs=PROBS):
    ans = {"topi2_write": {"zalo": {"content": "a", "homework": text, "notes": ""}}}  # the note has its own tests
    out, dropped = asyncio.run(v2.s4(fake(ans), "m", probs, gaps, {"habits": []}, _chains(), list(tasks), SEGS))
    return out["zalo"]["homework"], out["homework_source"], [d["reason"] for d in dropped]


FOCUS = {"node": "H8.03", "title": "Định lí Thalès trong tam giác (thuận, đảo); đường trung bình", "mistake": "m", "role": "focus"}
NEXT = {"node": "H8.02", "title": "Tính chất hình thang cân, hình bình hành", "mistake": "m", "role": "next"}


def test_homework_heard_in_the_lesson_is_kept_as_it_is():
    text = "Con làm bài 4, 5 trang 80, nộp thứ sáu."
    assert _homework(text, [FOCUS], [{"task": "bài 4, 5 trang 80", "due": "thứ sáu"}]) == (text, "heard", [])


def test_homework_set_without_saying_which_keeps_the_lead_in():
    got = _homework("dạng tính diện tích tam giác", [FOCUS], [{"task": "Làm bài tập (không nêu cụ thể)", "due": ""}])
    assert got == ("Gia sư đã giao bài về nhà; nên ưu tiên dạng tính diện tích tam giác", "heard", [])


def test_no_homework_heard_gives_a_suggestion_marked_as_one():
    got = _homework("Dạng chứng minh đường trung bình của tam giác, nhớ nêu đủ hai trung điểm", [FOCUS])
    assert got == ("Gợi ý luyện thêm: dạng chứng minh đường trung bình của tam giác, nhớ nêu đủ hai trung điểm", "suggested", [])
    assert _homework("Gợi ý luyện thêm: dạng tìm x", [FOCUS])[0] == "Gợi ý luyện thêm: dạng tìm x"


def test_a_suggestion_never_names_what_nobody_said():
    by_code = "Gợi ý luyện thêm: dạng bài về định lí Thalès trong tam giác và tính chất hình thang cân, hình bình hành"
    for text in ("Làm bài 4.6 trong sách", "dạng tìm x, ba đến năm bài", "dạng tìm x trang tám mươi", "dạng tìm x, nộp vào thứ sáu",
                 "gia sư giao dạng tìm x", "dạng tìm x, hạn nộp ngày mai"):
        assert _homework(text, [FOCUS, NEXT]) == (by_code, "suggested", ["suggestion_names_what_nobody_said"]), text
    for text in ("dạng tìm x, hạn chế nhầm dấu", "dạng chứng minh, nhớ nêu đủ hai trung điểm", "một dạng bài về bước thứ hai"):
        assert _homework(text, [FOCUS])[2] == [], text


def test_the_old_sentence_or_an_empty_answer_still_gives_a_suggestion():
    assert _homework("Bản ghi chưa ghi nhận bài tập về nhà; phụ huynh hỏi gia sư nếu cần.", [FOCUS])[:2] == (
        "Gợi ý luyện thêm: dạng bài về định lí Thalès trong tam giác", "suggested")
    unsure = dict(FOCUS, names=[{"node": "H8.03", "title": "a"}, {"node": "H7.05", "title": "b"}])
    text, source, _ = _homework("", [unsure], probs=[dict(p, skill_node="H8.02") for p in PROBS])
    assert source == "suggested" and text.startswith("Gợi ý luyện thêm: dạng bài về ") and "Thalès" not in text


def test_nothing_to_suggest_from_keeps_the_plain_sentence():
    assert _homework("", [], probs=[]) == ("Bản ghi chưa ghi nhận bài tập về nhà; phụ huynh hỏi gia sư nếu cần.", None, [])


# --- round 4: statuses, a second piece of evidence, tutor errors shown only when sure and not self-corrected

def _chains_r4(status0="candidate_misconception", status1="candidate_misconception", one0=False, one1=False):
    c = _chains()
    c["P1-X1"]["chain"][0].update(status=status0, one_token=one0)
    c["P1-X2"]["chain"][0].update(status=status1, one_token=one1)
    return c


def _synth(chains):
    ans = {"topi2_synth": {"misunderstandings": [{"what": "ghép sai cạnh", "procedure": "lấy cạnh kề thay cạnh tương ứng",
                                                  "skill_node": "H8.03", "refs": ["P1-X1#0", "P1-X2#0"]}]}}
    return asyncio.run(v2.s3(fake(ans), "m", PROBS, chains))[0]


def test_slip_and_reactivation_never_make_a_gap():
    s = _synth(_chains_r4(status0="reactivation"))
    assert s["misunderstandings"][0]["refs"] == ["P1-X2#0"]
    assert _synth(_chains_r4(status0="slip", status1="learning_new"))["misunderstandings"] == []


def test_one_token_errors_need_a_second_piece_of_evidence():
    assert _synth(_chains_r4(one0=True, one1=True))["misunderstandings"] == []
    assert _synth(_chains_r4(one0=True))["misunderstandings"][0]["procedure"] == "lấy cạnh kề thay cạnh tương ứng"


def test_tutor_error_is_shown_only_when_sure_and_not_self_corrected():
    probs = [{"id": "P1-X2", "start_seg": 3, "end_seg": 6, "topic": "hệ quả", "phase": "practise"}]
    ans = {"topi2_tutor_maths": {"tutor_errors": [
        {"seg": 5, "what": "60:15 = 5", "claimed": "60/15 = 5", "correct": "60/15 = 4", "sure": True, "self_corrected": False},
        {"seg": 5, "what": "nói nhầm rồi sửa", "claimed": "", "sure": True, "self_corrected": True},
        {"seg": 3, "what": "có thể nghe nhầm", "claimed": "", "sure": False, "self_corrected": False}]}}
    chains = {}
    asyncio.run(v2.s2b(fake(ans), "m", SEGS, 8, probs, chains))
    assert [e["show"] for e in chains["P1-X2"]["tutor_errors"]] == [True, False, False]


# --- round 5: statuses checked against the lesson; voting over runs

def _r5_chains(status, later_correct=False, phase="practise", learnt="unknown", learnt_seg=None):
    probs = [{"id": "A", "phase": phase, "learnt": learnt, "learnt_seg": learnt_seg, "skill_node": "H5.02", "start_seg": 0, "end_seg": 6}]
    chain = [{"seg": 1, "actor": "pupil", "move": "attempt", "correct": False, "skill_node": "H5.02", "status": status}]
    if later_correct:
        chain.append({"seg": 4, "actor": "pupil", "move": "attempt", "correct": True, "skill_node": "H5.02"})
    return probs, {"A": {"chain": chain, "tutor_errors": []}}


def test_learning_new_after_the_explanation_becomes_a_candidate():
    probs, ch = _r5_chains("learning_new", learnt="today", learnt_seg=0)
    v2.verify_statuses(probs, ch)
    assert ch["A"]["chain"][0]["status"] == "candidate_misconception"
    probs, ch = _r5_chains("learning_new", phase="teach")
    v2.verify_statuses(probs, ch)
    assert ch["A"]["chain"][0]["status"] == "learning_new"


def test_slip_and_reactivation_need_a_correct_move_in_the_lesson():
    probs, ch = _r5_chains("slip")
    assert v2.verify_statuses(probs, ch) and ch["A"]["chain"][0]["status"] == "candidate_misconception"
    probs, ch = _r5_chains("reactivation", later_correct=True)
    assert v2.verify_statuses(probs, ch) == [] and ch["A"]["chain"][0]["status"] == "reactivation"


def test_vote_keeps_majority_gaps_and_focus():
    def r(gaps):
        return {"plan": {"gaps": [{"node": n, "role": role, "moments": [{"t": t}]} for n, role, t in gaps], "watch": [], "check": []},
                "tutor_errors": [], "report": {}, "tips": {}}
    out = v2.vote([r([("H5.02", "focus", "0:35:35"), ("N5.06", "next", "1:13:36")]), r([("H5.02", "focus", "0:35:40")]),
                   r([("H8.03", "focus", "0:50:00")])])
    assert [(g["node"], g["role"], g["votes"]) for g in out["plan"]["gaps"]] == [("H5.02", "focus", 2), ("N5.06", "check", 1), ("H8.03", "check", 1)]
    # r7c: the same moment filed under two codes in two runs is one gap
    out = v2.vote([r([("N8.08", "focus", "0:02:15")]), r([("N9.15", "focus", "0:18:26")]), r([("N9.04", "next", "0:02:28")])])
    assert [(g["role"], g["votes"]) for g in out["plan"]["gaps"]][0] == ("focus", 2)

    # 2026-12-13: two skills every run lists apart stay two gaps, though one moment shows both
    both = r([("N8.05", "focus", "0:26:34"), ("N8.07", "next", "0:26:40")])
    out = v2.vote([both, both, r([("N8.05", "focus", "0:54:10"), ("N8.07", "next", "0:21:21")])])
    assert [(g["node"], g["votes"]) for g in out["plan"]["gaps"]] == [("N8.05", 3), ("N8.07", 3)]


def test_rank_shows_one_skill_once():
    synth = {"misunderstandings": [
        {"what": "a", "skill_node": "H8.03", "problems": ["P1-X1", "P1-X2"], "refs": ["P1-X1#0", "P1-X2#0"], "progress_later": False},
        {"what": "b", "skill_node": "H8.03", "problems": ["P1-X1"], "refs": ["P1-X1#0"], "progress_later": True}]}
    gaps = v2.rank(synth, _chains(), SEGS, 8)
    assert [(g["node"], g["role"]) for g in gaps] == [("H8.03", "focus")]


def test_rank_merges_one_skill_split_over_problems_into_one_high_gap():
    synth = {"misunderstandings": [
        {"what": "a", "skill_node": "H8.03", "problems": ["P1-X2"], "refs": ["P1-X2#0"], "progress_later": True},
        {"what": "b", "skill_node": "H8.03", "problems": ["P1-X1"], "refs": ["P1-X1#0"], "progress_later": False}]}
    gaps = v2.rank(synth, _chains(), SEGS, 8)
    assert [(g["node"], g["confidence"], g["role"]) for g in gaps] == [("H8.03", "high", "focus")]
    assert [m["seg"] for m in gaps[0]["moments"]] == [1, 4]


def test_s3_counts_a_tutor_correction_that_names_the_pupil_error_r6():
    ch = _chains()
    ch["P1-X1"]["chain"][1]["corrects"] = "ghép AM với AC thay vì AB"
    ch["P1-X2"]["chain"].append({"seg": 5, "actor": "tutor", "move": "explains", "quote": "x", "corrects": "không tính"})
    ans = {"topi2_synth": {"misunderstandings": [
        {"what": "ghép sai cạnh", "skill_node": "H8.03", "refs": ["P1-X1#1", "P1-X2#2"], "progress_later": False}]}}
    synth, _ = asyncio.run(v2.s3(fake(ans), "m", PROBS, ch))
    refs = synth["misunderstandings"][0]["refs"]
    assert "P1-X1#1" in refs and "P1-X2#2" not in refs  # an explanation is not a correction
    assert refs == ["P1-X1#0", "P1-X1#1", "P1-X2#0"]  # r11: every counted error on the skill is attached
    g = v2.rank(synth, ch, SEGS, 8)[0]
    assert any(m["by"] == "tutor" and m["what_wrong"] == "ghép AM với AC thay vì AB" for m in g["moments"])


def test_r7_teaching_answers_do_not_count_and_one_episode_is_watch():
    ch = _chains()
    ch["P1-X2"]["chain"][0]["independent"] = False
    PR = [PROBS[0], dict(PROBS[1], learnt="today")]
    ans = {"topi2_synth": {"misunderstandings": [
        {"what": "x", "skill_node": "H8.03", "refs": ["P1-X1#0", "P1-X2#0"], "progress_later": False}]}}
    synth, _ = asyncio.run(v2.s3(fake(ans), "m", PR, ch))
    assert synth["misunderstandings"][0]["refs"] == ["P1-X1#0"]
    assert asyncio.run(v2.s3(fake(ans), "m", PROBS, ch))[0]["misunderstandings"][0]["refs"] == ["P1-X1#0", "P1-X2#0"]
    ch["P1-X1"]["chain"][0]["help"] = "hint"  # r10b: a check needs a hint or the answer (M1)
    g = v2.rank(synth, ch, SEGS, 8)[0]
    assert (g["episodes"], g["role"]) == (1, "check")  # r8: one attempt is checked next lesson, not hidden


def test_r7_clean_drops_foreign_script():
    assert v2.clean("chu vi ngoài בלבד là đúng") == "chu vi ngoài là đúng"


def test_r8_one_attempt_is_a_check_and_the_vote_keeps_at_most_two():
    synth = {"misunderstandings": [{"what": "x", "skill_node": "H8.03", "problems": ["P1-X1"], "refs": ["P1-X1#0"], "progress_later": False}]}
    c = _chains()
    c["P1-X1"]["chain"][0]["help"] = "answer"  # r10b: a check needs a hint or the answer (M1)
    assert v2.rank(synth, c, SEGS, 8)[0]["role"] == "check"

    def r(gaps):
        return {"plan": {"gaps": [{"node": n, "role": role, "moments": [{"t": t}]} for n, role, t in gaps], "watch": [], "check": []},
                "tutor_errors": [], "report": {}, "tips": {}}
    out = v2.vote([r([("H5.02", "focus", "0:35:35"), ("N5.06", "next", "1:13:36"), ("N4.03", "check", "0:45:05")]),
                   r([("H5.02", "focus", "0:35:40")]), r([("H5.02", "focus", "0:35:40"), ("N3.05", "check", "1:38:00"), ("H3.01", "check", "0:10:00")])])
    roles = [(g["node"], g["role"]) for g in out["plan"]["gaps"]]
    assert roles[0] == ("H5.02", "focus") and len([x for x in roles if x[1] == "check"]) == 2


def test_r9_root_scope_and_unreadable_check_questions():
    m = {"what_wrong": "em coi √(x + 1) = 2 rồi trừ 1"}
    assert v2.root_scope_misread(m, "CĂN X CỘNG MỘT BẰNG HAI") is True
    assert v2.root_scope_misread(m, "CĂN CỦA X CỘNG MỘT BẰNG HAI") is False
    assert v2.root_scope_misread({"what_wrong": "nhân 20 với 15"}, "HAI MƯƠI NHÂN MƯỜI LĂM") is False
    assert v2._readable("x**2 - 4", "(x-2)*(x+2)") is True
    assert v2._readable("sqrt(x) - 2 > 0 voi x >= 0", "x > 4") is False


def test_r10_rulebook_m2_slip_m6_star_t1_one_tutor_error():
    ch = _chains()
    ch["P1-X1"]["chain"][0]["help"] = "pointed"
    ch["P1-X2"]["chain"].append({"seg": 6, "actor": "pupil", "move": "answer", "correct": True, "skill_node": "H8.03", "quote": "x"})
    ans = {"topi2_synth": {"misunderstandings": [{"what": "x", "skill_node": "H8.03", "refs": ["P1-X1#0", "P1-X2#0"], "progress_later": False}]}}
    synth, _ = asyncio.run(v2.s3(fake(ans), "m", PROBS, ch))
    assert synth["misunderstandings"][0]["refs"] == ["P1-X2#0"]  # M2: pointed at, right elsewhere -> slip
    res = {"chains": {"P1-X1": {"chain": [{"seg": 1, "actor": "pupil", "correct": False, "skill_node": "H8.03", "help": "answer"}]},
                      "P2-X1": {"chain": [{"seg": 7, "actor": "pupil", "correct": True, "skill_node": "H8.03"}]}},
           "map": {"problems": [{"id": "P1-X1"}, {"id": "P2-X1"}]},
           "plan": {"gaps": [{"node": "H8.03", "role": "focus", "refs": ["P1-X1#0"], "moments": [{"seg": 1}]}]},
           "tutor_errors": [{"seg": 2, "problem": "P9", "sure": True}, {"seg": 3, "problem": "P1-X1", "sure": True}]}
    out = v2.apply_rulebook(res, [{"start": i * 10} for i in range(10)])
    g = out["plan"]["gaps"][0]
    assert g["level"] == "improving" and g["star"]["seg"] == 7 and "M6" in g["rules"]
    assert [e["shown"] for e in out["tutor_errors"]] == [False, True]  # T1: the one on the focus problem
    assert out["tutor_stats"]["gave_answer_share"] == 1.0


def test_r10b_help_from_next_moves_check_needs_help_and_one_gap_per_code():
    ch = {"P1": {"chain": [{"seg": 1, "actor": "pupil", "correct": False, "help": "none"},
                           {"seg": 2, "actor": "tutor", "move": "asks"}, {"seg": 3, "actor": "tutor", "move": "hint"},
                           {"seg": 4, "actor": "pupil", "correct": True},
                           {"seg": 5, "actor": "pupil", "correct": False}, {"seg": 6, "actor": "pupil", "correct": True},
                           {"seg": 7, "actor": "pupil", "correct": False, "help": "hint"}]}}
    v2.derive_help(ch)
    assert [m.get("help") for m in ch["P1"]["chain"] if m["actor"] == "pupil" and m["correct"] is False] == ["hint", "none", "hint"]
    synth = {"misunderstandings": [{"what": "x", "skill_node": "H8.03", "problems": ["P1-X1"], "refs": ["P1-X1#0"], "progress_later": False}]}
    c2 = _chains()
    c2["P1-X1"]["chain"][0]["help"] = "none"
    assert v2.rank(synth, c2, SEGS, 8)[0]["role"] == "watch"  # fixed alone: not a check (M1)
    c2["P1-X1"]["chain"][0]["help"] = "answer"
    assert v2.rank(synth, c2, SEGS, 8)[0]["role"] == "check"

    def r(gaps):
        return {"plan": {"gaps": [{"node": n, "role": role, "moments": [{"t": t}]} for n, role, t in gaps], "watch": [], "check": []},
                "tutor_errors": [], "report": {}, "tips": {}}
    out = v2.vote([r([("N9.04", "focus", "0:02:15"), ("N9.04", "next", "0:32:20")]), r([("N9.04", "focus", "0:02:20"), ("N9.04", "next", "0:32:22")]), r([])])
    assert [g["node"] for g in out["plan"]["gaps"] if g["role"] != "check"] == ["N9.04"]


def test_r11_code_attaches_every_error_and_adds_an_unnamed_skill():
    ch = _chains()
    ans = {"topi2_synth": {"misunderstandings": [{"what": "x", "skill_node": "H8.03", "refs": ["P1-X1#0"]}]}}
    synth, _ = asyncio.run(v2.s3(fake(ans), "m", PROBS, ch))
    assert synth["misunderstandings"][0]["refs"] == ["P1-X1#0", "P1-X2#0"]
    synth, _ = asyncio.run(v2.s3(fake({"topi2_synth": {"misunderstandings": []}}), "m", PROBS, ch))
    assert [(m["skill_node"], m["source"]) for m in synth["misunderstandings"]] == [("H8.03", "code")]


def test_derive_help_drops_a_pupil_error_logged_twice_at_one_segment():
    from app.services.topi import v2
    chains = {"X1": {"chain": [
        {"seg": 3, "actor": "pupil", "move": "answer", "correct": False},
        {"seg": 3, "actor": "pupil", "move": "answer", "correct": False},
        {"seg": 4, "actor": "tutor", "move": "hint"},
        {"seg": 5, "actor": "pupil", "move": "answer", "correct": True}]}}
    changed = v2.derive_help(chains)
    assert len(chains["X1"]["chain"]) == 3
    assert chains["X1"]["chain"][0]["help"] == "hint"
    assert any(c["step"] == "dedup" for c in changed)


def test_a_habit_about_the_task_stays_and_a_condition_goes_anywhere():
    ans = {"topi2_synth": {
        "misunderstandings": [{"what": "em mất tập trung nên ghép sai cạnh", "skill_node": "H8.03", "refs": ["P1-X1#0", "P1-X2#0"]}],
        "habits": [{"lh": "LH1", "what": "chưa chú ý điều kiện của đề", "refs": ["P1-X2#0"], "why": "x"}],
        "slips": [{"ref": "P1-X1#0", "what": "hay quên đổi dấu"}]}}
    synth, dropped = asyncio.run(v2.s3(fake(ans), "m", PROBS, _chains()))
    assert synth["habits"] == [{"lh": "LH1", "what": "chưa chú ý điều kiện của đề", "refs": ["P1-X2#0"]}]
    assert not any("tập trung" in m["what"] for m in synth["misunderstandings"]) and synth["slips"] == []
    assert {"step": "S3", "label": "misunderstanding", "reason": "names_a_condition"} in dropped


# --- decision 2026-12-18: LH6 is "hỏi khi bí"; a question that only confirms is no habit, no praise, no gap

def test_a_confirmation_question_is_no_habit_and_lh6_is_asking_when_stuck():
    chains = {"P1-X1": {"chain": [
        {"seg": 1, "actor": "pupil", "move": "question", "quote": "dấu trừ đúng không ạ?", "correct": None},
        {"seg": 4, "actor": "pupil", "move": "question", "quote": "em không làm tiếp được, bước này làm sao ạ", "correct": None}],
        "tutor_errors": []}}
    ans = {"topi2_synth": {"misunderstandings": [], "slips": [], "habits": [
        {"lh": "LH6", "what": "em hỏi lại dấu trừ cho chắc", "refs": ["P1-X1#0"]},       # only confirms
        {"lh": "LH3", "what": "em hỏi lại để kiểm tra dấu", "refs": ["P1-X1#0"]},       # no other habit either
        {"lh": "LH6", "what": "em hỏi khi không làm tiếp được", "refs": ["P1-X1#1", "P1-X1#0"]}]}}
    synth, dropped = asyncio.run(v2.s3(fake(ans), "m", PROBS[:1], chains))
    assert synth["habits"] == [{"lh": "LH6", "what": "em hỏi khi không làm tiếp được", "refs": ["P1-X1#1"]}]
    assert [d["reason"] for d in dropped] == ["a_confirmation_is_no_habit"] * 2
    assert "hỏi khi bí" in v2.S3_SYSTEM and "dấu trừ đúng không ạ?" in v2.S3_SYSTEM and "not any other habit" in v2.S3_SYSTEM


def _alone_chains():
    return {"P1-X1": {"chain": [
        {"seg": 1, "actor": "pupil", "move": "attempt", "quote": "am trên ac", "correct": False},
        {"seg": 2, "actor": "pupil", "move": "attempt", "quote": "à không, am trên ab", "correct": True},   # own mistake fixed
        {"seg": 3, "actor": "tutor", "move": "hint", "quote": "bài hai cho mn song song bc"},
        {"seg": 4, "actor": "pupil", "move": "answer", "quote": "mn trên bc", "correct": True},           # right after a hint
        {"seg": 5, "actor": "pupil", "move": "answer", "quote": "bằng hai phải không ạ", "correct": True},  # a confirmation
        {"seg": 6, "actor": "pupil", "move": "answer", "quote": "x bằng ba", "correct": True}],             # alone
        "tutor_errors": []}}


def test_done_alone_is_what_the_pupil_got_right_without_help_own_fixes_first():
    got = v2.done_alone(PROBS, _alone_chains())
    assert [(x["seg"], x["fixes_own_mistake"], x["topic"]) for x in got] == [(2, True, "tỉ số"), (6, False, "tỉ số")]
    assert v2.done_alone(PROBS, _chains()) == []  # nothing right: nothing to praise
    many = {"P1-X1": {"chain": [{"seg": i, "actor": "pupil", "move": "answer", "quote": "x", "correct": True} for i in range(30)]}}
    assert [x["seg"] for x in v2.done_alone(PROBS, many, most=3)] == [0, 10, 20]  # spread over the lesson


def _note(notes, gaps, chains):
    seen = {}

    async def llm(client, **kw):
        seen.update(kw)
        return {"zalo": {"content": "a", "homework": "x", "notes": notes}}
    out, dropped = asyncio.run(v2.s4(llm, "m", PROBS, gaps, {"habits": []}, chains, [], SEGS))
    return out["zalo"]["notes"], [d["reason"] for d in dropped if d["label"] == "zalo.notes"], json.loads(seen["prompt"])


def test_the_parent_note_never_praises_a_question():
    notes, reasons, sent = _note("Con chủ động hỏi lại khi chưa chắc về dấu. Con cần luyện thêm phần định lí Ta-lét.",
                                 [FOCUS], _alone_chains())
    assert notes == "Con cần luyện thêm phần định lí Ta-lét." and reasons == ["praise_is_a_question"]
    assert [x["seg"] for x in sent["done_alone"]] == [2, 6]
    assert "done_alone" in v2.S4_SYSTEM and "never invent it" in v2.S4_SYSTEM
    assert "asks about what they do not understand" not in v2.S4_SYSTEM


def test_the_parent_note_praises_a_question_that_names_the_stuck_step():
    """Decision 2026-12-19."""
    def chains(said):
        return {"P1-X1": {"chain": [{"seg": 1, "actor": "pupil", "move": "question", "quote": said, "correct": None}], "tutor_errors": []}}
    good = "Con biết hỏi đúng chỗ chưa hiểu về quy tắc đổi dấu."
    notes, reasons, sent = _note(good, [], chains("sao chỗ này lại đổi dấu ạ?"))
    assert (notes, reasons) == (good, []) and sent["asked_at_a_step"] == [{"topic": "tỉ số", "seg": 1, "quote": "sao chỗ này lại đổi dấu ạ?"}]
    assert _note("Con chủ động hỏi khi chưa hiểu bài.", [], chains("sao chỗ này lại đổi dấu ạ?"))[0] == v2.NO_NOTE  # says nothing
    for said in ("em không hiểu", "bằng mấy ạ?", "dấu trừ đúng không ạ?"):
        notes, reasons, sent = _note(good, [], chains(said))
        assert (notes, reasons, sent["asked_at_a_step"]) == (v2.NO_NOTE, ["praise_is_a_question"], []), said


def test_with_nothing_done_alone_and_no_topic_the_parent_note_praises_nothing():
    assert _note("Con làm bài rất tốt.", [], _chains())[:2] == (v2.NO_NOTE, ["praise_without_a_step_done_alone"])
    # a blank note would make the live backend drop the whole report
    assert _note("", [], _chains())[:2] == (v2.NO_NOTE, [])
    assert _note("Con chủ động hỏi lại khi chưa chắc về dấu.", [FOCUS], _alone_chains())[0] == v2.NO_NOTE
    assert _note("Con tự phát hiện và sửa lỗi ghép cạnh.", [], _alone_chains())[:2] == ("Con tự phát hiện và sửa lỗi ghép cạnh.", [])
    assert _note("Con cần luyện thêm phần định lí Ta-lét.", [FOCUS], _chains())[:2] == ("Con cần luyện thêm phần định lí Ta-lét.", [])
