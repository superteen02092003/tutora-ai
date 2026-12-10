"""Topi v2 lean (round 12): one call for several problems, the same code checks as v2."""
import asyncio

from app.services.topi import v2_lean
from test_topi_v2 import SEGS, fake


def test_windows_group_up_to_the_window_size(monkeypatch):
    probs = [{"id": f"X{i}", "start_seg": i * 10, "end_seg": i * 10 + 5} for i in range(12)]
    monkeypatch.setattr(v2_lean, "WINDOW_PROBLEMS", 5)
    assert [len(w) for w in v2_lean.windows(probs, 500)] == [5, 5, 2]
    monkeypatch.setattr(v2_lean, "WINDOW_PROBLEMS", 1)  # r12b default: one call a problem
    assert len(v2_lean.windows(probs, 500)) == 12


def test_s2_lean_checks_each_problem_like_v2():
    probs = [{"id": "X1", "start_seg": 0, "end_seg": 2, "phase": "practise", "topic": "tỉ số", "skill_node": "H8.03"},
             {"id": "X2", "start_seg": 3, "end_seg": 6, "phase": "practise", "topic": "hệ quả", "skill_node": "H8.03"}]
    ans = {"topi2_lean_chain": {"problems": [
        {"id": "X1", "chain": [{"seg": 1, "move": "attempt", "correct": False, "skill_node": "H8.03"},
                               {"seg": 6, "move": "attempt", "correct": False}],   # outside X1 range (0-4) -> dropped
         "tutor_errors": []},
        {"id": "X2", "chain": [{"seg": 4, "move": "attempt", "correct": False, "skill_node": "H8.03"}],
         "tutor_errors": [{"seg": 5, "what": "60:15=5", "right": "4", "claimed": "60/15 = 5", "correct": "60/15 = 4", "sure": True}]}]}}
    chains, dropped = asyncio.run(v2_lean.s2_lean(fake(ans), "m", SEGS, 8, probs))
    assert [m["seg"] for m in chains["X1"]["chain"]] == [1]
    assert [e["seg"] for e in chains["X2"]["tutor_errors"]] == [5] and chains["X2"]["tutor_errors"][0]["show"]
    assert any(d["reason"] == "speaker_move_or_seg" for d in dropped)
