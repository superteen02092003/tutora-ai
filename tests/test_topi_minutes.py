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


# Decision 2026-12-18: "Em đang làm tốt" names only what em did right on their own.
TURNS = [{"start": 0, "speaker": "tutor", "text": "a bình trừ b bình bằng gì"},
         {"start": 8, "speaker": "student", "text": "bằng a trừ b nhân a cộng b"},      # 1 right, alone
         {"start": 15, "speaker": "student", "text": "dấu trừ đúng không ạ?"},           # 2 only confirms
         {"start": 20, "speaker": "tutor", "text": "nhớ là bình phương của hiệu nhé"},   # 3 hint
         {"start": 25, "speaker": "student", "text": "a bình trừ hai ab cộng b bình"},   # 4 right after the hint
         {"start": 30, "speaker": "student", "text": "x bằng năm"},                      # 5 wrong
         {"start": 35, "speaker": "student", "text": "à em nhầm, x bằng một"}]           # 6 own mistake fixed
CHAINS = {"P1": {"chain": [{"seg": i, "actor": "tutor" if i == 3 else "pupil", "quote": TURNS[i]["text"], **m} for i, m in [
    (1, {"move": "answer", "correct": True}), (2, {"move": "question", "correct": None}), (3, {"move": "hint"}),
    (4, {"move": "answer", "correct": True}), (5, {"move": "answer", "correct": False}), (6, {"move": "answer", "correct": True})]]}}
STRENGTHS = [{"text": "Em tự nêu đúng a^2 - b^2.", "seg": 1, "quote": "bằng a trừ b nhân a cộng b"},
             {"text": "Em hỏi lại về dấu.", "seg": 2, "quote": "dấu trừ"},                          # praises a question
             {"text": "Em cẩn thận với dấu trừ.", "seg": 2, "quote": "dấu trừ đúng không"},          # rests on a confirmation
             {"text": "Em viết đúng bình phương của hiệu.", "seg": 4, "quote": "a bình trừ hai ab"},  # right after a hint
             {"text": "Em tìm ra x bằng năm.", "seg": 5, "quote": "x bằng năm"},                     # wrong
             {"text": "Em tự thấy mình nhầm và sửa lại x.", "seg": 6, "quote": "em nhầm"}]


def _strengths(chains):
    async def llm(client, **kw):
        return {"summary": "Ôn.", "strengths": STRENGTHS}
    return asyncio.run(minutes.write(llm, "m", TURNS, [], [], [], "[]", chains))


def test_a_strength_is_only_what_em_did_right_on_their_own():
    m, dropped = _strengths(CHAINS)
    assert m["strengths"] == ["Em tự nêu đúng a² − b².", "Em tự thấy mình nhầm và sửa lại x."]
    assert [d["reason"] for d in dropped] == ["praise_is_a_question", "confirmation_question", "after_help", "not_right_alone"]


def test_without_chains_the_words_alone_still_rule_out_a_question():
    m, dropped = _strengths(None)
    assert [d["reason"] for d in dropped] == ["praise_is_a_question", "confirmation_question"]
    assert len(m["strengths"]) == minutes.MAX_STRENGTHS


def test_the_minutes_prompt_never_asks_for_praise_of_a_question():
    assert "DID RIGHT ON THEIR OWN" in minutes.SYSTEM and "never invent praise" in minutes.SYSTEM
    assert "dấu trừ đúng không ạ?" in minutes.SYSTEM
    for gone in ("em hỏi lại về dấu", "asking me about what em does not understand", "Nearly every lesson has one"):
        assert gone not in minutes.SYSTEM


def test_a_question_that_names_the_stuck_step_is_a_strength():
    """Decision 2026-12-19."""
    def run(said, text="Em hỏi đúng chỗ bí: vì sao phải đổi dấu."):
        turns = [{"start": 0, "speaker": "student", "text": said}]
        chains = {"P1": {"chain": [{"seg": 0, "actor": "pupil", "move": "question", "correct": None, "quote": said}]}}

        async def llm(client, **kw):
            return {"summary": "Ôn.", "strengths": [{"text": text, "seg": 0, "quote": said}]}
        m, dropped = asyncio.run(minutes.write(llm, "m", turns, [], [], [], "[]", chains))
        return m["strengths"], [d["reason"] for d in dropped]
    assert run("sao chỗ này lại đổi dấu ạ?") == (["Em hỏi đúng chỗ bí: vì sao phải đổi dấu."], [])
    for said in ("em không hiểu", "bằng mấy ạ?", "dấu trừ đúng không ạ?"):
        assert run(said) == ([], ["praise_is_a_question"]), said
    assert run("sao chỗ này lại đổi dấu ạ?", "Em chủ động hỏi bài.") == ([], ["praise_is_a_question"])
    assert "hỏi đúng chỗ bí" in minutes.SYSTEM
