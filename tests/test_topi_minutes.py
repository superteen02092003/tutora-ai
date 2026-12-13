"""Topi v2 minutes: the tutor's summary of the lesson, every claim about a person resting on a turn."""
import asyncio
import json

from app.services.topi import minutes, v2

SEGS = [{"start": 0, "speaker": "tutor", "text": "a bình trừ b bình bằng gì"},
        {"start": 8, "speaker": "student", "text": "bằng a trừ b nhân a cộng b"},
        {"start": 20, "speaker": "tutor", "text": "nhớ kiểm tra lại dấu nhé"},
        {"start": 30, "speaker": "tutor", "text": "bài này về nhà làm"}]


def run(answer):
    seen = {}

    async def llm(client, **kw):
        seen.update(kw)
        return answer
    out = asyncio.run(minutes.write(llm, "m", SEGS, [{"topic": "hằng đẳng thức", "start_seg": 0, "end_seg": 3}],
                                    [{"title": "Hằng đẳng thức", "mistake": "nhầm dấu"}], [], "[]"))
    return out, seen


def test_formulas_read_as_formulas():
    assert minutes.pretty_maths("(a-b)^3 = a^3 - 3*a^2*b + 3*a*b^2 - b^3") == "(a-b)³ = a³ − 3a²b + 3ab² − b³"
    assert minutes.pretty_maths("2*3 và x^(10)") == "2·3 và x¹⁰"
    assert minutes.pretty_maths("lớp 8, 19:00-21:00") == "lớp 8, 19:00-21:00"


def test_no_segment_numbers_in_what_the_tutor_reads():
    assert minutes.tidy("Ở đoạn 14, bạn hỏi em.") == "Ở đoạn này, bạn hỏi em."
    assert minutes.tidy("Em làm đoạn thẳng 5 cm") == "Em làm đoạn thẳng 5 cm"


def test_a_claim_needs_its_turn_and_its_speaker():
    (m, dropped), seen = run({
        "summary": "Ôn a^2 - b^2.", "sections": [{"title": "Ôn", "details": ["x^2", ""]}, {"title": "", "details": []}],
        "strengths": [{"text": "Em tự nêu a^2 - b^2.", "seg": 1, "quote": "bằng a trừ b nhân a cộng b"},
                      {"text": "Em thành thạo căn bậc hai.", "seg": 1, "quote": "căn bậc hai"},   # never said
                      {"text": "Em hỏi hay.", "seg": 0, "quote": "a bình trừ b bình bằng gì"}],  # the tutor's turn
        "tutorComments": [{"text": "Nhớ kiểm tra dấu.", "seg": 3, "quote": "kiểm tra lại dấu"}],  # one turn off: kept
        "decisions": [{"text": "Bài tập: làm bài cuối ở nhà.", "seg": 3, "quote": "bài này về nhà làm"}],
        "keyPoints": ["a^2 - b^2 = (a-b)(a+b)"]})
    assert m["strengths"] == ["Em tự nêu a² − b²."]
    assert m["tutorComments"] == ["Nhớ kiểm tra dấu."] and len(m["decisions"]) == 1
    assert m["sections"] == [{"title": "Ôn", "details": ["x²"]}]
    assert [d["label"] for d in dropped] == ["strengths", "strengths"]
    assert "nhầm dấu" in seen["prompt"]  # the gaps go along, so a strength cannot contradict one


def test_no_answer_gives_no_minutes():
    (m, dropped), _ = run({})
    assert m is None and dropped[0]["reason"] == "empty"


def test_the_tutors_slip_never_reaches_the_tips_writer():
    seen = {}

    async def llm(client, **kw):
        seen.update(kw)
        return {"tips": {"try_next": {"skill": "", "text": "Hỏi em: “Dấu của b^3 là gì?”", "seg": 0}}}
    chains = {"P1": {"chain": [{"seg": 0, "actor": "tutor", "move": "asks", "quote": "a bình"}],
                     "tutor_errors": [{"seg": 0, "what": "nói sai dấu", "right": "trừ", "show": True, "sure": True}]}}
    out, _ = asyncio.run(v2.s4(llm, "m", [], [], {}, chains, [], SEGS))
    assert "nói sai dấu" not in seen["prompt"] and "tutor_errors" not in json.loads(seen["prompt"])
    assert out["tips"]["try_next"]["text"] == "Hỏi em: “Dấu của b³ là gì?”"


def test_each_gap_brings_the_tutors_turns_near_it():
    seen = {}

    async def llm(client, **kw):
        seen.update(kw)
        return {}
    chains = {"P1": {"chain": [{"seg": 0, "actor": "tutor", "move": "asks"}], "tutor_errors": []},
              "P2": {"chain": [{"seg": 3, "actor": "tutor", "move": "sets_task"}], "tutor_errors": []}}
    gaps = [{"title": "A", "mistake": "a", "role": "focus", "moments": [{"seg": 0}]},
            {"title": "B", "mistake": "b", "role": "next", "moments": [{"seg": 3}]}]
    asyncio.run(v2.s4(llm, "m", [], gaps, {}, chains, [], SEGS))
    sent = json.loads(seen["prompt"])
    assert sent["focus"]["tutor_segs"] == [0] and sent["other_gaps"][0]["tutor_segs"] == [3]


def test_terminal_codes_never_reach_the_app():
    assert v2.clean("Khi tính \x1b[?m-2 + 3\x1b[0m, em nhầm") == "Khi tính -2 + 3, em nhầm"
