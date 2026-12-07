"""Topi tìm được nhiều kỹ năng hơn: bài dài chia phần, kỹ năng gốc của bài, lỗ hổng từ bài sai và bài cần gợi ý.

Từ run 2026-12-07 (toptutor-main): trên 4 buổi validation, Topi chỉ tìm ra 37 trong 163 đoạn kỹ năng
người chấm gắn; 56 đoạn bị bỏ là kỹ năng lớp dưới, 16 đoạn nằm sau chỗ mô hình ngừng đọc.
"""
import asyncio

from app.services.topi import checker, evidence, levels, plan


def _segs(n, step):
    return [{"start": i * step, "speaker": "tutor", "text": f"câu {i}"} for i in range(n)]


def test_short_lesson_is_one_part():
    assert evidence.chunks(_segs(10, 60)) == [(0, 10)]


def test_long_lesson_splits_by_time_and_keeps_every_segment():
    parts = evidence.chunks(_segs(120, 60))  # 2 tiếng, mỗi đoạn 1 phút
    assert parts == [(0, 30), (30, 60), (60, 90), (90, 120)]


def test_prompt_keeps_whole_lesson_indices():
    p = evidence.build_prompt(_segs(5, 60)[2:4], 8, first=2)
    assert '"i": 2' in p and '"i": 3' in p and '"i": 0' not in p


def test_merge_renames_exercises_and_their_events():
    a = {"exercises": [{"id": "X1", "start_seg": 0, "end_seg": 2}],
         "pupil_events": [{"type": "error", "seg": 1, "exercise_id": "X1"}], "check_pass_removed": 1}
    b = {"exercises": [{"id": "X1", "start_seg": 40, "end_seg": 45}],
         "tutor_events": [{"type": "question_open", "seg": 41, "exercise_id": "X1"}], "check_pass_removed": 2}
    m = evidence.merge([a, b])
    assert [e["id"] for e in m["exercises"]] == ["P1-X1", "P2-X1"]
    assert m["pupil_events"][0]["exercise_id"] == "P1-X1"
    assert m["tutor_events"][0]["exercise_id"] == "P2-X1"
    assert m["check_pass_removed"] == 3


def test_extract_calls_once_per_part_and_keeps_only_also_nodes_with_their_own_moment(monkeypatch):
    calls = []

    async def fake(client, *, prompt, **_):
        calls.append(prompt)
        return {"exercises": [{"id": "X1", "start_seg": 0, "end_seg": 0, "skill_node": "N8.05",
                               "also_nodes": [{"node": "N6.03", "seg": 0, "quote": "câu 0"},
                                              {"node": "N6.03", "seg": 0, "quote": "câu 0"},
                                              {"node": "N8.05", "seg": 0, "quote": "câu 0"},
                                              "N7.01", {"node": "KHÔNG-CÓ", "seg": 0, "quote": "x"},
                                              {"node": "N7.02", "seg": None, "quote": "x"}]}]}
    monkeypatch.setattr("app.services.topi.evidence.generate_json", fake)
    raw = asyncio.run(evidence.extract(None, model="m", segments=_segs(120, 60), grade=9))
    assert len(calls) == 4
    assert len(raw["exercises"]) == 4
    # trùng, trùng nút chính, dạng cũ chỉ có mã, nút lạ và không có đoạn đều bị bỏ
    assert raw["exercises"][0]["also_nodes"] == [{"node": "N6.03", "seg": 0, "quote": "câu 0"}]


def test_checker_drops_an_also_node_whose_moment_is_not_in_the_exercise():
    segs = [{"start": 0, "speaker": "tutor", "text": "bài hai nhé"}, {"start": 5, "speaker": "student", "text": "căn bốn bằng hai"},
            {"start": 9, "speaker": "student", "text": "em không biết"}]
    ev = {"exercises": [{"id": "X1", "start_seg": 0, "end_seg": 1, "quote": "bài hai", "skill_node": "N9.04",
                         "also_nodes": [{"node": "N8.05", "seg": 1, "quote": "căn bốn bằng hai"},
                                        {"node": "N9.06", "seg": 1, "quote": "căn bốn bằng hai"},
                                        {"node": "N7.01", "seg": 2, "quote": "em không biết"}],
                         "mistake": "nhầm căn", "mistake_seg": 1, "mistake_quote": "không có câu này"}]}
    ex = checker.check_evidence(ev, segs)["exercises"][0]
    assert [a["node"] for a in ex["also_nodes"]] == ["N8.05"]  # N9.06 dùng lại khoảnh khắc, N7.01 ngoài bài
    assert ex["mistake"] == "" and ex["mistake_quote"] is None


def test_also_nodes_become_observations_marked_also():
    ev = {"exercises": [{"id": "X1", "start_seg": 3, "quote": "bài 2", "result": "pupil_with_help", "skill_node": "N9.04",
                         "also_nodes": [{"node": "N8.05", "seg": 4, "quote": "căn bốn"}]}], "pupil_events": []}
    obs = levels.apply(ev, [], "2026-12-07", grade=9)["observations"]
    assert {(o["node"], o["outcome"], o.get("source")) for o in obs} == {("N9.04", "hint", None), ("N8.05", "hint", "also")}
    assert [o["seg"] for o in obs if o["node"] == "N8.05"] == [4]


def test_also_node_with_its_own_error_is_wrong_once():
    ev = {"exercises": [{"id": "X1", "start_seg": 3, "quote": "bài 2", "result": "pupil_with_help",
                         "skill_node": "N9.04", "also_nodes": [{"node": "N8.05", "seg": 4, "quote": "căn bốn"}]}],
          "pupil_events": [{"type": "error", "exercise_id": "X1", "skill_node": "N8.05"}]}
    obs = [o for o in levels.apply(ev, [], "2026-12-07", grade=9)["observations"] if o["node"] == "N8.05"]
    assert [o["outcome"] for o in obs] == ["wrong"]


def test_also_node_observation_never_makes_a_gap():
    ev = {"exercises": [{"id": "X1"}],
          "pupil_events": [{"type": "response", "seg": 4, "exercise_id": "X1", "quality": "partial", "quote": "bằng hai x"}]}
    obs = [{"node": "N8.05", "outcome": "wrong", "exercise_id": "X1", "seg": 4, "quote": "căn bốn", "source": "also"}]
    assert plan.rank_gaps(ev, [], observations=obs) == []


def test_wrong_or_hinted_exercise_is_a_gap_only_with_an_error_moment():
    ev = {"exercises": [{"id": "X1"}, {"id": "X2"}, {"id": "X3"}],
          "pupil_events": [{"type": "response", "seg": 4, "exercise_id": "X1", "quality": "partial", "quote": "bằng hai"},
                           {"type": "response", "seg": 10, "exercise_id": "X2", "quality": "none", "quote": "em không biết"}]}
    obs = [{"node": "N9.04", "outcome": "hint", "exercise_id": "X1", "seg": 3},
           {"node": "N9.15", "outcome": "wrong", "exercise_id": "X2", "seg": 9},
           {"node": "N9.06", "outcome": "wrong", "exercise_id": "X3", "seg": 15},  # không có khoảnh khắc sai
           {"node": "N9.05", "outcome": "alone", "exercise_id": "X1", "seg": 12}]
    assert plan.rank_gaps(ev, []) == []  # trước: chỉ đếm "error"
    assert {g["node"] for g in plan.rank_gaps(ev, [], observations=obs)} == {"N9.04", "N9.15"}


def test_hint_on_a_standard_skill_is_not_a_gap_but_wrong_is():
    states = [{"node": "N9.04", "level": "standard"}, {"node": "N9.15", "level": "standard"}]
    ev = {"pupil_events": [{"type": "response", "seg": 2, "exercise_id": "X1", "quality": "partial", "quote": "bằng hai"},
                           {"type": "response", "seg": 6, "exercise_id": "X2", "quality": "none", "quote": "em không biết"}]}
    obs = [{"node": "N9.04", "outcome": "hint", "exercise_id": "X1"}, {"node": "N9.15", "outcome": "wrong", "exercise_id": "X2"}]
    assert {g["node"] for g in plan.rank_gaps(ev, states, observations=obs)} == {"N9.15"}


def test_one_off_arithmetic_slip_is_never_the_focus():
    ev = {"pupil_events": [{"type": "error", "seg": 5, "exercise_id": "X1", "skill_node": "N3.04",
                            "error_type": "calculation", "wrong": "4*2 = 9", "right": "4*2 = 8", "quote": "bốn nhân hai bằng chín"}],
          "exercises": []}
    gaps = plan.rank_gaps(ev, [])
    assert [(g["node"], g["confidence"], g["role"]) for g in gaps] == [("N3.04", "low", "watch")]


def test_same_slip_in_two_problems_still_counts():
    ev = {"pupil_events": [{"type": "error", "seg": 5, "exercise_id": "X1", "skill_node": "N3.04", "error_type": "calculation"},
                           {"type": "error", "seg": 9, "exercise_id": "X2", "skill_node": "N3.04", "error_type": "calculation"}]}
    assert plan.rank_gaps(ev, [])[0]["confidence"] == "high"


def test_far_lower_grade_skill_is_never_the_focus_and_ranks_after_the_topic():
    ev = {"exercises": [{"id": "X1", "skill_node": "N9.04"}, {"id": "X2", "skill_node": "N9.04"}],
          "pupil_events": [
              {"type": "error", "seg": 5, "exercise_id": "X1", "skill_node": "N5.04", "error_type": "concept", "quote": "a"},
              {"type": "error", "seg": 9, "exercise_id": "X2", "skill_node": "N5.04", "error_type": "concept", "quote": "b"},
              {"type": "error", "seg": 12, "exercise_id": "X1", "skill_node": "N9.04", "error_type": "concept", "quote": "c"},
              {"type": "error", "seg": 15, "exercise_id": "X2", "skill_node": "N9.04", "error_type": "concept", "quote": "d"}]}
    gaps = plan.rank_gaps(ev, [], grade=9)
    assert [(g["node"], g["role"]) for g in gaps] == [("N9.04", "focus"), ("N5.04", "next")]
    assert gaps[1]["far_below"] and not gaps[0]["far_below"]


def test_gap_from_a_hinted_exercise_quotes_the_pupil_not_the_task():
    ev = {"exercises": [{"id": "X1", "start_seg": 2, "quote": "CÂU BA NÀY"}],
          "pupil_events": [{"type": "response", "seg": 4, "exercise_id": "X1", "quality": "partial", "quote": "bằng hai x"}],
          "tutor_events": [{"type": "error_pointed", "seg": 5, "exercise_id": "X1", "quote": "xem lại dấu"}]}
    obs = [{"node": "N9.04", "outcome": "wrong", "exercise_id": "X1", "seg": 2, "quote": "CÂU BA NÀY"}]
    g = plan.rank_gaps(ev, [], observations=obs)[0]
    assert (g["quote"], g["quote_by"], g["seg"]) == ("bằng hai x", "pupil", 4)


def test_gap_uses_the_checked_mistake_description_first():
    ev = {"exercises": [{"id": "X1", "start_seg": 2, "quote": "CÂU BA", "mistake": "dùng công thức diện tích khi đề hỏi chu vi",
                         "mistake_seg": 6, "mistake_quote": "ba phẩy mười bốn nhân năm nhân năm"}],
          "pupil_events": [{"type": "response", "seg": 4, "exercise_id": "X1", "quality": "partial", "quote": "bằng hai x"}]}
    obs = [{"node": "H5.03", "outcome": "wrong", "exercise_id": "X1", "seg": 2}]
    g = plan.rank_gaps(ev, [], observations=obs)[0]
    assert g["mistake"] == "dùng công thức diện tích khi đề hỏi chu vi" and g["seg"] == 6


def test_wrong_exercise_without_any_moment_is_not_a_gap():
    obs = [{"node": "N9.04", "outcome": "wrong", "exercise_id": "X1", "seg": 2, "quote": "CÂU BA NÀY"}]
    assert plan.rank_gaps({"exercises": [], "pupil_events": []}, [], observations=obs) == []


from app.services.topi import report  # noqa: E402


def test_report_evidence_leaves_out_unclear_segments_and_carries_top_gap():
    segs = [{"start": 0, "speaker": "tutor", "text": "bài một"},
            {"start": 5, "speaker": "tutor", "text": "[KHÔNG RÕ] chép tám file"},
            {"start": 9, "speaker": "student", "text": "bằng hai x"}]
    ev = {"exercises": [], "tutor_events": [{"type": "question_open", "seg": 1, "quote": "chép tám file"}],
          "pupil_events": [{"type": "response", "seg": 2, "quote": "bằng hai x"}],
          "homework_tasks": [{"seg": 1, "quote": "chép tám file", "task": "chép tám file"}]}
    gaps = [{"title": "Rút gọn biểu thức chứa căn", "confidence": "medium", "seg": 2, "quote": "bằng hai x"},
            {"title": "Bảng nhân", "confidence": "low", "seg": 2, "quote": "x"}]
    items = report.evidence_items(ev, segs, gaps)
    ids = {i["id"] for i in items}
    assert "T1" not in ids and "P1" in ids
    assert [i["skill"] for i in items if i["type"] == "gap"] == ["Rút gọn biểu thức chứa căn"]


def test_report_must_name_the_top_gap_and_drops_draft_label():
    raw = report._clean({"lesson_content": {"text": "a", "cites": []}, "homework": {"text": "b", "cites": []},
                         "tutor_notes": {"text": "Bản nháp: con làm tốt", "cites": ["P1"]},
                         "zalo": {"content": "a", "homework": "b", "notes": "Bản nháp: c"}}, {"P1", "G1"})
    assert raw["tutor_notes"]["text"] == "con làm tốt" and raw["zalo"]["notes"] == "c"
    assert "tutor_notes không nêu lỗ hổng ưu tiên G1" in report.problems(raw, [], has_gap=True)
    assert report.problems(raw, [], has_gap=False) == []


def test_internal_ids_never_reach_tutor_or_parent_text():
    assert report.strip_ids("Con cần ưu tiên G1: luyện đổi đơn vị độ dài.") == "Con cần ưu tiên luyện đổi đơn vị độ dài."
    assert not report.has_ids(report.strip_ids("G1 P14 P2-X3 X3 T5 hw1 Gia sư"))
    assert not report.has_ids("Con học hình thang, lớp 5, định lí Pytago")
    raw = report._clean({"lesson_content": {"text": "a", "cites": []}, "homework": {"text": "b", "cites": []},
                         "tutor_notes": {"text": "c", "cites": ["G1"]},
                         "zalo": {"content": "a", "homework": "b", "notes": "Con cần ưu tiên G1: x"}}, {"G1"})
    assert any("mã nội bộ" in p for p in report.problems(raw, [], has_gap=True))


# --- j. a skill taught as new today is learning, not a gap, until it goes wrong after the explanation

def _taught_lesson():
    return {
        "taught_today": [{"node": "H8.03", "seg": 10, "quote": "định lí ta lét"}],
        "exercises": [{"id": "X1", "skill_node": "H8.03"}, {"id": "X2", "skill_node": "H8.03"}, {"id": "X3", "skill_node": "H8.03"}],
        "pupil_events": [
            {"type": "error", "seg": 5, "exercise_id": "X1", "skill_node": "H8.03", "error_type": "concept", "quote": "trước khi giảng"},
            {"type": "response", "seg": 14, "exercise_id": "X2", "quality": "partial", "quote": "ad trên ab"},
            {"type": "response", "seg": 30, "exercise_id": "X3", "quality": "none", "quote": "em không biết"},
        ],
    }


def test_taught_today_hints_and_errors_before_the_explanation_are_not_gaps():
    ev = _taught_lesson()
    obs = [{"node": "H8.03", "outcome": "hint", "exercise_id": "X2", "seg": 12}]
    assert plan.rank_gaps(ev, [], observations=obs, grade=8) == []


def test_taught_today_wrong_after_the_explanation_is_a_gap_but_not_the_focus_unless_repeated():
    ev = _taught_lesson()
    obs = [{"node": "H8.03", "outcome": "wrong", "exercise_id": "X3", "seg": 28}]
    g = plan.rank_gaps(ev, [], observations=obs, grade=8)
    assert [(x["node"], x["taught_today"], x["role"]) for x in g] == [("H8.03", True, "next")]


def test_taught_today_wrong_twice_after_the_explanation_can_be_the_focus():
    ev = _taught_lesson()
    ev["pupil_events"] += [{"type": "error", "seg": 40, "exercise_id": "X2", "skill_node": "H8.03", "error_type": "concept", "quote": "a"},
                           {"type": "error", "seg": 45, "exercise_id": "X3", "skill_node": "H8.03", "error_type": "concept", "quote": "b"}]
    g = plan.rank_gaps(ev, [], grade=8)
    assert (g[0]["node"], g[0]["confidence"], g[0]["role"]) == ("H8.03", "high", "focus")


def test_checker_keeps_taught_today_only_with_the_tutors_words():
    segs = [{"start": 0, "speaker": "tutor", "text": "hôm nay học định lí ta lét"}, {"start": 5, "speaker": "student", "text": "dạ"}]
    ev = {"taught_today": [{"node": "H8.03", "seg": 0, "quote": "định lí ta lét"}, {"node": "H8.04", "seg": 1, "quote": "đồng dạng"}]}
    assert [t["node"] for t in checker.check_evidence(ev, segs)["taught_today"]] == ["H8.03"]


# --- k. right skill for the operation; tutor-only "wrong" is not a maths gap; watch gaps not shown

def test_operation_mismatch_moves_a_wrong_product_off_an_addition_node():
    assert checker.operation_mismatch("40*30 = 1280", "Cộng, trừ các số có đến 5 chữ số (nhớ không quá hai lượt)")
    assert not checker.operation_mismatch("40*30 = 1280", "Nhân với, chia cho số có một chữ số; chia hết, chia có dư")
    assert checker.operation_mismatch("314 - 113 = 210", "Bảng nhân, bảng chia 2–9")
    assert not checker.operation_mismatch("-x + 2 = 5", "Cộng, trừ số nguyên (trừ số âm)")
    assert not checker.operation_mismatch("", "Cộng, trừ số thập phân")
    assert not checker.operation_mismatch("(a+b)*h/2", "Diện tích hình tam giác, hình thang")


def test_checker_clears_the_node_of_an_error_filed_under_the_wrong_operation():
    segs = [{"start": 0, "speaker": "student", "text": "một nghìn hai trăm tám mươi"}]
    ev = {"pupil_events": [{"type": "error", "seg": 0, "quote": "một nghìn hai trăm tám mươi", "skill_node": "N3.03",
                            "error_type": "calculation", "wrong": "40*30 = 1280", "right": "40*30 = 1200"}]}
    out = checker.check_evidence(ev, segs)
    assert out["pupil_events"][0]["skill_node"] == ""
    assert {"label": "pupil_events[0].skill_node", "reason": "operation_mismatch"} in out["check"]["dropped"]


def test_tutor_saying_wrong_without_what_is_not_a_gap():
    ev = {"exercises": [{"id": "X1"}],
          "tutor_events": [{"type": "error_pointed", "seg": 5, "exercise_id": "X1", "quote": "sai rồi"}]}
    obs = [{"node": "N8.08", "outcome": "wrong", "exercise_id": "X1", "seg": 4}]
    assert plan.rank_gaps(ev, [], observations=obs) == []


def test_watch_gaps_are_kept_apart_from_what_the_tutor_sees(monkeypatch):
    async def fake(client, **_):
        return {"check": [], "memory": [], "warmup": []}
    monkeypatch.setattr("app.services.topi.plan.generate_json", fake)
    ev = {"pupil_events": [{"type": "error", "seg": 5, "exercise_id": "X1", "skill_node": "N3.04", "error_type": "calculation",
                            "wrong": "4*2 = 9", "right": "4*2 = 8", "quote": "bốn nhân hai bằng chín"}]}
    out = asyncio.run(plan.build(None, model="m", evidence=ev, states=[], grade=9, last_homework=None))
    assert out["gaps"] == [] and [g["node"] for g in out["watch"]] == ["N3.04"]
