"""Topi tìm được nhiều kỹ năng hơn: bài dài chia phần, kỹ năng gốc của bài, lỗ hổng từ bài sai và bài cần gợi ý.

Từ run 2026-12-07 (toptutor-main): trên 4 buổi validation, Topi chỉ tìm ra 37 trong 163 đoạn kỹ năng
người chấm gắn; 56 đoạn bị bỏ là kỹ năng lớp dưới, 16 đoạn nằm sau chỗ mô hình ngừng đọc.
"""
import asyncio

from app.services.topi import evidence, levels, plan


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


def test_extract_calls_once_per_part(monkeypatch):
    calls = []

    async def fake(client, *, prompt, **_):
        calls.append(prompt)
        return {"exercises": [{"id": "X1", "start_seg": 0, "end_seg": 0, "skill_node": "N8.05",
                               "also_nodes": ["N6.03", "N6.03", "N8.05", "KHÔNG-CÓ"]}]}
    monkeypatch.setattr("app.services.topi.evidence.generate_json", fake)
    raw = asyncio.run(evidence.extract(None, model="m", segments=_segs(120, 60), grade=9))
    assert len(calls) == 4
    assert len(raw["exercises"]) == 4
    # trùng, trùng nút chính và nút không có trong bản đồ đều bị bỏ
    assert raw["exercises"][0]["also_nodes"] == ["N6.03"]


def test_also_nodes_become_observations():
    ev = {"exercises": [{"id": "X1", "start_seg": 3, "quote": "bài 2", "result": "pupil_with_help",
                         "skill_node": "N9.04", "also_nodes": ["N8.05"]}], "pupil_events": []}
    obs = levels.apply(ev, [], "2026-12-07", grade=9)["observations"]
    assert {(o["node"], o["outcome"]) for o in obs} == {("N9.04", "hint"), ("N8.05", "hint")}


def test_also_node_with_its_own_error_is_wrong_once():
    ev = {"exercises": [{"id": "X1", "start_seg": 3, "quote": "bài 2", "result": "pupil_with_help",
                         "skill_node": "N9.04", "also_nodes": ["N8.05"]}],
          "pupil_events": [{"type": "error", "exercise_id": "X1", "skill_node": "N8.05"}]}
    obs = [o for o in levels.apply(ev, [], "2026-12-07", grade=9)["observations"] if o["node"] == "N8.05"]
    assert [o["outcome"] for o in obs] == ["wrong"]


def test_wrong_or_hinted_exercise_is_a_gap_without_an_error_event():
    ev = {"exercises": [], "pupil_events": [{"type": "response", "seg": 4}]}
    obs = [{"node": "N9.04", "outcome": "hint", "seg": 3, "quote": "bài 2"},
           {"node": "N9.15", "outcome": "wrong", "seg": 9, "quote": "bài 5"},
           {"node": "N9.05", "outcome": "alone", "seg": 12, "quote": "bài 6"}]
    assert plan.rank_gaps(ev, []) == []  # trước: chỉ đếm "error"
    nodes = {g["node"] for g in plan.rank_gaps(ev, [], observations=obs)}
    assert nodes == {"N9.04", "N9.15"}


def test_hint_on_a_standard_skill_is_not_a_gap_but_wrong_is():
    states = [{"node": "N9.04", "level": "standard"}, {"node": "N9.15", "level": "standard"}]
    obs = [{"node": "N9.04", "outcome": "hint"}, {"node": "N9.15", "outcome": "wrong"}]
    assert {g["node"] for g in plan.rank_gaps({}, states, observations=obs)} == {"N9.15"}
