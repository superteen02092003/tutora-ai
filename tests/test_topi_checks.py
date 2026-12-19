"""Topi v1 — kiểm tra bằng code (không gọi mạng): trích dẫn, người nói, SymPy, luật mức."""
from app.services.topi import checker, levels, mathcheck

SEGS = [
    {"start": 0.0, "speaker": "tutor", "text": "Bài 3 nhé: tính 5 − (x − 4)."},
    {"start": 5.0, "speaker": "student", "text": "Dạ, bằng 1 − x ạ."},
    {"start": 9.0, "speaker": "tutor", "text": "Xem lại dấu ở dòng này, dấu trừ trước ngoặc."},
    {"start": 14.0, "speaker": "student", "text": "À, là 9 − x."},
]


# ---------- checker
def test_normalise_keeps_vietnamese_marks():
    assert checker.normalise("  Dạ, BẰNG 1 − x ạ. ") == "dạ bằng 1 x ạ"


def test_quote_must_be_in_its_segment():
    kept, dropped, _ = checker.check_labels(
        [{"seg": 1, "quote": "bằng 1 − x"}, {"seg": 1, "quote": "bằng 2 − x"}], SEGS,
        kind="pupil_events", expected_speaker="student")
    assert len(kept) == 1 and dropped[0]["reason"] == "quote_not_in_segment"


def test_quote_in_neighbour_segment_is_moved_to_it():
    kept, _, _ = checker.check_labels([{"seg": 2, "quote": "là 9 − x"}], SEGS,
                                      kind="pupil_events", expected_speaker="student")
    assert kept[0]["seg"] == 3 and kept[0]["ts"] == 14.0


def test_wrong_speaker_is_dropped():
    _, dropped, _ = checker.check_labels([{"seg": 2, "quote": "xem lại dấu"}], SEGS,
                                         kind="pupil_events", expected_speaker="student")
    assert dropped[0]["reason"] == "wrong_speaker"


def test_bad_seg_is_dropped():
    _, dropped, _ = checker.check_labels([{"seg": 99, "quote": "x"}], SEGS, kind="flags", expected_speaker=None)
    assert dropped[0]["reason"] == "bad_seg"


def test_check_evidence_blanks_node_of_unproven_exercise():
    ev = {"exercises": [{"id": "X1", "start_seg": 0, "end_seg": 3, "quote": "bài 7", "skill_node": "N7.03"}],
          "tutor_events": [{"type": "error_pointed", "seg": 2, "quote": "xem lại dấu ở dòng này"}],
          "pupil_events": [], "flags": [], "homework_set": {"seg": None, "quote": ""}}
    out = checker.check_evidence(ev, SEGS)
    assert out["exercises"][0]["skill_node"] == "" and out["check"]["kept"] == 1


# ---------- mathcheck
def test_expression_answer_checked():
    assert mathcheck.verify("7 - (2*x - 5)", "12 - 2*x") is True
    assert mathcheck.verify("7 - (2*x - 5)", "2 - 2*x") is False


def test_unicode_minus_and_powers():
    assert mathcheck.verify("(x + 3)(x − 1) − (x − 2)(x + 2)", "2x + 1") is True
    assert mathcheck.verify("x² − 25", "(x - 5)*(x + 5)") is True


def test_equation_answer_checked():
    assert mathcheck.verify("3*x - (x - 6) = 10", "x = 2") is True
    assert mathcheck.verify("3*x - (x - 6) = 10", "x = 3") is False


def test_unsafe_input_rejected():
    assert mathcheck.verify("__import__('os').system('x')", "0") is False
    assert mathcheck.verify("", "1") is None


def test_identity():
    assert mathcheck.identity_holds("-(a - b) = -a + b") is True
    assert mathcheck.identity_holds("-(a - b) = -a - b") is False
    assert mathcheck.identity_holds("no equals here") is None


# ---------- levels (decision of 2026-11-11: a star per level moved up)
def test_first_seen_earns_no_star():
    ev = {"exercises": [{"id": "X1", "result": "pupil_alone", "skill_node": "N8.01", "start_seg": 0}], "pupil_events": []}
    out = levels.apply(ev, [], "2026-11-09")
    assert out["first_seen"] == [{"node": "N8.01", "level": "improving"}] and out["proposed_changes"] == []


def test_to_do_to_improving_gives_one_star():
    ev = {"exercises": [{"id": "X1", "result": "pupil_with_help", "skill_node": "N7.03", "start_seg": 0}], "pupil_events": []}
    st = [{"node": "N7.03", "level": "to_do", "first_seen": "2026-11-02"}]
    ch = levels.apply(ev, st, "2026-11-09")["proposed_changes"]
    assert ch == [{"node": "N7.03", "from": "to_do", "to": "improving", "star": True, "rule": "R-improving", "evidence_segs": [0]}]


def test_standard_needs_two_alone_in_a_later_lesson():
    two = {"exercises": [{"id": "X1", "result": "pupil_alone", "skill_node": "N7.03", "start_seg": 0},
                         {"id": "X2", "result": "pupil_alone", "skill_node": "N7.03", "start_seg": 1}], "pupil_events": []}
    one = {"exercises": two["exercises"][:1], "pupil_events": []}
    st = [{"node": "N7.03", "level": "improving", "first_seen": "2026-11-02"}]
    assert levels.apply(two, st, "2026-11-12")["proposed_changes"][0]["to"] == "standard"
    assert levels.apply(one, st, "2026-11-12")["proposed_changes"] == []
    same_day = [{"node": "N7.03", "level": "improving", "first_seen": "2026-11-12"}]
    assert levels.apply(two, same_day, "2026-11-12")["proposed_changes"] == []


def test_mastered_after_three_weeks_only():
    ev = {"exercises": [{"id": "X1", "result": "pupil_alone", "skill_node": "N8.05", "start_seg": 0}], "pupil_events": []}
    early = [{"node": "N8.05", "level": "standard", "first_seen": "2026-10-12", "standard_since": "2026-11-01"}]
    late = [{"node": "N8.05", "level": "standard", "first_seen": "2026-10-12", "standard_since": "2026-10-19"}]
    assert levels.apply(ev, early, "2026-11-09")["proposed_changes"] == []
    assert levels.apply(ev, late, "2026-11-09")["proposed_changes"][0]["to"] == "mastered"


def test_error_after_standard_moves_down_without_star():
    ev = {"exercises": [{"id": "X1", "result": "tutor_solved", "skill_node": "N8.05", "start_seg": 0}], "pupil_events": []}
    st = [{"node": "N8.05", "level": "standard", "first_seen": "2026-10-12", "standard_since": "2026-10-19"}]
    ch = levels.apply(ev, st, "2026-11-09")["proposed_changes"][0]
    assert ch["to"] == "improving" and ch["star"] is False


def test_unfinished_exercise_does_not_block_standard():
    # Buổi 28/10: chữa bài về nhà, hai bài tự làm đúng, bài thứ ba chưa so sánh hết đỉnh.
    ev = {"exercises": [{"id": "X1", "result": "pupil_alone", "skill_node": "N10.04", "start_seg": 5},
                        {"id": "X2", "result": "pupil_alone", "skill_node": "N10.04", "start_seg": 9},
                        {"id": "X3", "result": "not_finished", "skill_node": "N10.04", "start_seg": 11}],
          "pupil_events": []}
    st = [{"node": "N10.04", "level": "improving", "first_seen": "2026-10-26"}]
    out = levels.apply(ev, st, "2026-10-28")
    assert [o["outcome"] for o in out["observations"]] == ["alone", "alone", "unfinished"]
    assert out["proposed_changes"][0]["to"] == "standard"
    # Như buổi 28/10 thật: bài chưa xong còn mang một lỗi (quên so một đỉnh).
    ev["pupil_events"] = [{"type": "error", "exercise_id": "X3", "skill_node": "N10.04"}]
    assert levels.apply(ev, st, "2026-10-28")["proposed_changes"][0]["to"] == "standard"


def test_more_errors_than_alone_blocks_standard():
    ev = {"exercises": [{"id": f"X{i}", "result": r, "skill_node": "N7.03", "start_seg": i}
                        for i, r in enumerate(["pupil_alone", "pupil_alone", "tutor_solved", "tutor_solved"])],
          "pupil_events": []}
    st = [{"node": "N7.03", "level": "improving", "first_seen": "2026-11-02"}]
    assert levels.apply(ev, st, "2026-11-12")["proposed_changes"] == []


def test_unfinished_with_an_error_still_counts_wrong():
    ev = {"exercises": [{"id": "X1", "result": "not_finished", "skill_node": "N10.04", "start_seg": 0}],
          "pupil_events": [{"type": "error", "exercise_id": "X1", "skill_node": "N10.04"}]}
    assert levels.apply(ev, [], "2026-10-28")["observations"][0]["outcome"] == "wrong"


def test_only_unfinished_is_first_seen_to_do():
    ev = {"exercises": [{"id": "X1", "result": "not_finished", "skill_node": "N10.04", "start_seg": 0}], "pupil_events": []}
    assert levels.apply(ev, [], "2026-10-28")["first_seen"] == [{"node": "N10.04", "level": "to_do"}]


def test_self_corrected_error_is_not_alone():
    ev = {"exercises": [{"id": "X1", "result": "pupil_alone", "skill_node": "N7.03", "start_seg": 0}],
          "pupil_events": [{"type": "error", "exercise_id": "X1", "skill_node": "N7.03"}]}
    obs = levels.apply(ev, [], "2026-11-09")["observations"]
    assert obs[0]["outcome"] == "hint"


# ---------- decision 2026-12-18: a confirmation question, and what the pupil did right on their own
def test_a_confirmation_question_is_read_from_the_end_of_a_sentence():
    for said in ("dấu trừ đúng không ạ?", "Phải không ạ?", "x bằng hai à cô", "có phải là trung điểm không ạ",
                 "Em ra x bằng 2. Đúng không cô?", "em làm đúng chưa ạ", "bằng hai hả"):
        assert checker.is_confirmation(said), said
    for said in ("bằng a trừ b nhân a cộng b", "a trừ a thì được không", "x phải không âm", "vế phải bằng không",
                 "sao lại đổi dấu hả cô", "à em hiểu rồi, x bằng 2", "em làm xong rồi ạ", "đúng rồi ạ", "", None):
        assert not checker.is_confirmation(said), said


def test_praise_of_asking_is_found_and_praise_of_a_step_is_not():
    for text in ("Em hỏi lại về dấu.", "Con chủ động hỏi khi chưa hiểu.", "em đã xác nhận lại", "Em biết hỏi khi bí"):
        assert checker.praises_a_question(text), text
    for text in ("Em giải câu hỏi b đúng.", "Em tự sửa dấu trừ.", "Con trả lời đúng câu hỏi của gia sư."):
        assert not checker.praises_a_question(text), text


def test_only_a_question_that_names_the_stuck_step_is_worth_praise():
    """Decision 2026-12-19."""
    def asks(said, **m):
        return checker.asks_at_a_step({"actor": "pupil", "move": "question", "quote": said, **m})
    for said in ("sao chỗ này lại đổi dấu ạ?", "em không hiểu bước quy đồng mẫu", "Sao lại đổi dấu hả cô?",
                 "làm thế nào để tìm mẫu chung ạ", "em bí chỗ phân tích thành nhân tử"):
        assert asks(said), said
    for said in ("em không hiểu", "bài này làm sao ạ?", "chỗ này là sao ạ", "bước này làm thế nào ạ", "kết quả câu này bằng mấy ạ?",
                 "đáp án bài đổi dấu là gì ạ", "cô giải giúp em bài phân thức với, em không biết làm", "dấu trừ đúng không ạ?",
                 "sao đổi dấu ạ, đổi dấu phải không ạ?", "", None):
        assert not asks(said), said
    assert not asks("sao chỗ này lại đổi dấu ạ?", unclear=True) and not asks("sao chỗ này lại đổi dấu ạ?", actor="tutor")
    assert not asks("sao chỗ này lại đổi dấu ạ?", move="answer")


def test_praise_of_a_question_says_what_it_was_about():
    for text in ("Em hỏi đúng chỗ bí: vì sao phải đổi dấu.", "Con biết hỏi đúng chỗ chưa hiểu về quy tắc đổi dấu."):
        assert checker.praises_a_named_question(text), text
    for text in ("Con chủ động hỏi khi chưa hiểu bài.", "Em hỏi lại dấu trừ cho chắc.", "Em tự sửa dấu trừ."):
        assert not checker.praises_a_named_question(text), text


def test_not_on_own_says_why():
    hint = {"actor": "tutor", "move": "hint"}
    ok = {"actor": "pupil", "move": "answer", "correct": True, "quote": "x bằng ba"}
    assert checker.not_on_own([ok], 0) is None
    assert checker.not_on_own([{"actor": "pupil", "correct": False}, ok], 1) is None          # own mistake fixed
    assert checker.not_on_own([hint, ok], 1) == "after_help"
    assert checker.not_on_own([dict(ok, unclear=True)], 0) == "not_right_alone"
    assert checker.not_on_own([dict(ok, independent=False)], 0) == "not_right_alone"
    assert checker.not_on_own([dict(ok, quote="ba phải không ạ")], 0) == "a_question"
