"""Topi v2 lean (round 12): one call for several problems, the same code checks as v2."""
import asyncio

import pytest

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


FAR = [dict(x, start=i * 60) for i, x in enumerate(SEGS)]  # a minute apart: two turns are two moments


def _analysis(gaps, pid="P1"):
    """One run's analysis: gaps as (node, role, seg)."""
    chain = [{"seg": s, "actor": "pupil", "move": "attempt", "correct": False, "quote": "x"} for _, _, s in gaps]
    rows = [{"node": n, "title": n, "mistake": f"{n}?", "role": role, "refs": [f"{pid}#{i}"],
             "moments": [{"seg": s, "t": v2_lean.v2._t(FAR[s]["start"])}]} for i, (n, role, s) in enumerate(gaps)]
    return {"map": {"problems": [{"id": pid, "phase": "practise", "topic": "t"}], "homework_tasks": []},
            "chains": {pid: {"chain": chain, "tutor_errors": []}}, "synthesis": {}, "tutor_errors": [], "dropped": [],
            "plan": {"gaps": rows, "watch": []}}


def _voted(monkeypatch, results, n=3):
    queue, wrote = list(results), []

    async def analyse(*_):
        x = queue.pop(0)
        if isinstance(x, Exception):
            raise x
        return x

    async def llm(client, *, feature, prompt, **_):
        wrote.append((feature, prompt))
        return {"summary": "Ôn."} if feature == "topi2_minutes" else {"zalo": {"content": "a", "notes": "b"}}
    monkeypatch.setattr(v2_lean, "_analyse", analyse)
    return asyncio.run(v2_lean.run_voted(None, FAR, 8, model="m", n=n, llm=llm)), wrote


def test_texts_are_written_once_from_the_gaps_two_runs_agree_on(monkeypatch):
    out, wrote = _voted(monkeypatch, [_analysis([("N5.06", "focus", 5)], "A"), _analysis([("H8.03", "focus", 1)], "B"),
                                      _analysis([("H8.03", "focus", 1)], "C")])
    first = out["plan"]["gaps"][0]
    assert (first["node"], first["role"], first["votes"]) == ("H8.03", "focus", 2)
    assert [g["node"] for g in out["plan"]["gaps"]] == ["H8.03"]  # one run alone saw N5.06: kept, not shown
    assert [(g["node"], g["role"]) for g in out["plan"]["watch"]] == [("N5.06", "watch")]
    assert out["votes"]["runs"] == 3 and len(out["votes"]["each"]) == 3
    assert sorted(f for f, _ in wrote) == ["topi2_minutes", "topi2_write"]
    assert all("H8.03?" in p for _, p in wrote)
    stored = {f"{pid}#{k}" for pid, c in out["chains"].items() for k in range(len(c["chain"]))}
    assert first["refs"] and set(first["refs"]) <= stored


def test_a_failed_run_does_not_lose_the_lesson(monkeypatch):
    out, _ = _voted(monkeypatch, [RuntimeError("429"), _analysis([("H8.03", "focus", 1)]), _analysis([("H8.03", "focus", 1)])])
    assert out["votes"]["runs"] == 2 and out["plan"]["gaps"][0]["votes"] == 2
    out, _ = _voted(monkeypatch, [RuntimeError("429"), RuntimeError("429"), _analysis([("H8.03", "focus", 1)])])
    assert out["votes"]["runs"] == 1 and out["plan"]["gaps"][0]["node"] == "H8.03"


def test_the_pupil_is_not_blamed_where_the_tutor_may_be_wrong():
    def chain():
        return [{"seg": 10, "actor": "tutor", "move": "correction", "corrects": "nhầm dấu"},
                {"seg": 12, "actor": "pupil", "move": "attempt", "correct": "partial", "what_wrong": "dấu", "corrects": ""},
                {"seg": 20, "actor": "tutor", "move": "correction", "corrects": "quên hệ số"}]
    rule, dropped = chain(), []
    v2_lean.spare_pupil("P1", rule, [{"seg": 10, "what": "a² + 2ab − b²", "claimed": "", "sure": True}], dropped)
    assert [m["corrects"] for m in rule] == ["", "", "quên hệ số"]  # the next exchange still counts
    assert rule[1]["correct"] is None and rule[1]["unclear"] and len(dropped) == 2
    unsure = chain()
    v2_lean.spare_pupil("P1", unsure, [{"seg": 10, "what": "a² + 2ab − b²?", "claimed": "", "sure": False}], [])
    assert unsure[0]["corrects"] == "" and unsure[1]["correct"] == "partial"
    number = chain()
    v2_lean.spare_pupil("P1", number, [{"seg": 10, "what": "3*16 = 30", "claimed": "3*16 = 30", "sure": True}], [])
    assert number[0]["corrects"] == "" and number[1]["correct"] == "partial"  # a wrong number spoils its own turn only


def test_one_moment_under_three_names_is_one_gap_with_an_open_name(monkeypatch):
    # S39: the runs agree where the pupil is stuck (turn 2), not on the skill.
    out, wrote = _voted(monkeypatch, [_analysis([("N8.05", "focus", 2)]), _analysis([("N8.07", "focus", 2)]),
                                      _analysis([("N8.02", "check", 2)])])
    (g,) = out["plan"]["gaps"]
    assert g["role"] == "focus" and g["title"] == "Chưa chắc: n8.05 hoặc n8.07"
    assert g["node"] is None and "star" not in g          # counts for no skill in the profile
    assert [x["node"] for x in g["names"]] == ["N8.05", "N8.07"] and g["moments"][0]["seg"] == 2
    s4 = next(p for f, p in wrote if f == "topi2_write")
    assert '"skill_unsure": ["N8.05", "N8.07"]' in s4


def test_a_name_two_runs_give_is_not_open(monkeypatch):
    out, _ = _voted(monkeypatch, [_analysis([("N8.05", "focus", 2)]), _analysis([("N8.05", "focus", 2)]),
                                  _analysis([("N8.07", "focus", 2)])])
    assert [(g["node"], g.get("names")) for g in out["plan"]["gaps"]] == [("N8.05", None)]


def test_runs_that_share_no_moment_still_show_one_open_gap(monkeypatch):
    out, _ = _voted(monkeypatch, [_analysis([("N6.06", "focus", 0)]), _analysis([("N8.02", "check", 2)]),
                                  _analysis([("N8.05", "focus", 5)])])
    (g,) = out["plan"]["gaps"]
    assert {x["node"] for x in g["names"]} == {"N6.06", "N8.05"} and [m["seg"] for m in g["moments"]] == [0, 5]
    assert not {"N6.06", "N8.05"} & {w["node"] for w in out["plan"]["watch"]}


def test_one_run_alone_with_a_gap_shows_none(monkeypatch):
    out, _ = _voted(monkeypatch, [_analysis([("N6.06", "focus", 0)]), _analysis([]), _analysis([])])
    assert out["plan"]["gaps"] == []


def test_a_vote_with_gaps_has_a_first_gap(monkeypatch):
    out, _ = _voted(monkeypatch, [_analysis([("N8.07", "next", 2)]), _analysis([("N8.07", "check", 2)]), _analysis([])])
    assert [(g["node"], g["role"]) for g in out["plan"]["gaps"]] == [("N8.07", "focus")]


def test_the_app_order_follows_the_vote_not_the_single_runs(monkeypatch):
    runs = [_analysis([("N6.06", "focus", 0), ("N8.07", "next", 5)]), _analysis([("N8.07", "focus", 5), ("N6.06", "next", 0)]),
            _analysis([("N8.07", "focus", 5)])]
    for r in runs:
        for i, g in enumerate(r["plan"]["gaps"]):
            g["rank"] = 2 - i
    out, _ = _voted(monkeypatch, runs)
    assert [(g["node"], g["rank"]) for g in out["plan"]["gaps"]] == [("N8.07", 1), ("N6.06", 2)]


def test_a_lost_run_is_tried_again_and_a_short_vote_says_so(monkeypatch):
    ok = [("N8.05", "focus", 2)]
    out, _ = _voted(monkeypatch, [RuntimeError(), _analysis(ok), _analysis(ok), _analysis(ok)])
    assert out["plan"]["runs"] == {"read": 3, "asked": 3}
    out, _ = _voted(monkeypatch, [RuntimeError(), RuntimeError(), _analysis(ok), RuntimeError(), RuntimeError()])
    assert out["plan"]["runs"] == {"read": 1, "asked": 3}


def test_one_run_is_tried_again_once_when_it_fails(monkeypatch):
    out, wrote = _voted(monkeypatch, [RuntimeError("connection reset"), _analysis([("H8.03", "focus", 1)])], n=1)
    assert out["plan"]["gaps"][0]["node"] == "H8.03" and "votes" not in out
    assert sorted(f for f, _ in wrote) == ["topi2_minutes", "topi2_write"]
    with pytest.raises(RuntimeError):
        _voted(monkeypatch, [RuntimeError("a"), RuntimeError("b")], n=1)


def test_the_minutes_get_the_chains_to_check_each_strength(monkeypatch):
    seen = {}

    async def write(*args):
        seen["chains"] = args[-1]
        return {"summary": "Ôn.", "strengths": []}, []

    async def llm(client, **_):
        return {}
    monkeypatch.setattr(v2_lean.minutes, "write", write)
    a = _analysis([("H8.03", "focus", 1)])
    out = asyncio.run(v2_lean._finish(a, FAR, "m", llm))
    assert seen["chains"] is a["chains"] and out["minutes"]["strengths"] == []
