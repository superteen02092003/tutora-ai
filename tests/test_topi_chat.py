"""Topi chat: hồ sơ do code tính, kiểm tra trích dẫn, và endpoint với mô hình giả."""
import asyncio

from app.services.topi import chat, profile


def _seg(start, speaker, text):
    return {"start": start, "speaker": speaker, "text": text}


SEGS = [
    _seg(10, "tutor", "tỉ số nào bằng nhau em"),
    _seg(12, "student", "ec"),
    _seg(20, "tutor", "sai rồi lấy bd trên ba"),
    _seg(30, "tutor", "thế ad bằng bao nhiêu"),
    _seg(33, "student", "ad bằng năm phần tám nhân ba"),
    _seg(40, "student", "dc bằng hai phẩy năm"),
]


def _topi(correct_last=False):
    return {
        "map": {"problems": [{"id": "P1-X1", "skill_node": "H8.03"}]},
        "chains": {
            "P1-X1": {"chain": [
                {"seg": 1, "actor": "pupil", "move": "answer", "skill_node": "H8.03", "correct": False,
                 "help": "", "quote": "ec", "what_wrong": "nêu EC"},
                {"seg": 4, "actor": "pupil", "move": "answer", "skill_node": "H8.03", "correct": True,
                 "help": "none", "quote": "ad bằng năm phần tám nhân ba"},
                {"seg": 5, "actor": "pupil", "move": "answer", "skill_node": "H8.03",
                 "correct": True if correct_last else "partial", "help": "", "quote": "dc bằng hai phẩy năm"},
            ]},
            # cùng lượt 1 bị gắn thêm vào bài khác với kỹ năng khác: lượt chỉ thuộc một kỹ năng
            "P2-X1": {"chain": [{"seg": 1, "actor": "pupil", "move": "answer", "skill_node": "T8.01",
                                 "correct": True, "help": "", "quote": "ec"}]},
        },
        "plan": {"gaps": [{"node": "H8.03", "role": "focus", "level": "open"}]},
    }


def test_profile_counts_partial_apart_and_one_turn_one_skill():
    f = profile.lesson_facts(_topi(), SEGS)
    h = f["H8.03"]
    assert (h["errors"], h["unfinished"], h["solo_right"], h["solo_strong"]) == (1, 1, 1, 1)
    assert "T8.01" not in f  # lượt 1 thuộc H8.03 (kỹ năng của bài P1-X1)
    assert h["error_moments"][0]["tutor_before"] == "tỉ số nào bằng nhau em"


def test_status_strict():
    L1 = {"lesson_id": "A", "date": "2026-12-01", "topi": _topi(), "segments": SEGS}
    clean = {"map": {"problems": [{"id": "P1-X1", "skill_node": "H8.03"}]},
             "chains": {"P1-X1": {"chain": [{"seg": 4, "actor": "pupil", "move": "answer", "skill_node": "H8.03",
                                             "correct": True, "help": "", "quote": "ad bằng năm phần tám nhân ba"}]}}}
    L2 = {"lesson_id": "B", "date": "2026-12-04", "topi": clean, "segments": SEGS}
    p = profile.build("x", [L2, L1])
    assert [x["lesson"] for x in p["lessons"]] == ["A", "B"]
    assert p["skills"]["H8.03"]["status"] == "improving"
    p2 = profile.build("x", [L1, L2], corrections=[{"lesson": "A", "skill": "H8.03", "kind": "not_a_gap"}])
    assert p2["skills"]["H8.03"]["status"] != "improving"


def test_counts_are_precomputed():
    p = profile.build("x", [{"lesson_id": "A", "date": "2026-12-01", "topi": _topi(), "segments": SEGS}])
    c = chat.counts(p)
    assert c["by_lesson"]["A"]["errors"] == 1 and c["by_lesson"]["A"]["solo_right"] == 1
    assert c["by_skill"]["H8.03"]["total"]["unfinished"] == 1


def test_resolve_lessons_from_question():
    L = [{"lesson_id": i, "date": d} for i, d in
         [("A", "2026-11-27"), ("B", "2026-11-28"), ("C", "2026-12-01"), ("D", "2026-12-04")]]
    assert chat.resolve_lessons("Buổi 4/12 em sai gì?", L) == ["D"]
    assert chat.resolve_lessons("so với ngày 27 tháng 11", L, focus="C") == ["C", "A"]
    assert chat.resolve_lessons("buổi gần nhất thế nào", L) == ["D"]
    assert chat.resolve_lessons("buổi đầu tiên em ra sao", L) == ["A"]
    assert chat.resolve_lessons("buổi thứ 2", L) == ["B"]
    assert chat.resolve_lessons("buổi trước em có hiểu không", L, focus="C") == ["C", "B"]
    assert chat.resolve_lessons("em tiến bộ thế nào", L) == []
    sk = {"A": {"H8.03"}, "B": {"H8.03"}, "C": {"H8.03"}, "D": {"N8.07"}}
    assert chat.resolve_lessons("So với buổi đầu tiên, em có bớt nhầm không?", L, skills_by_lesson=sk) == ["A", "C"]
    assert chat.resolve_lessons("qua các buổi vừa rồi em thế nào", L) == []
    assert chat.resolve_lessons("hôm nay em có mệt không", L, focus="B") == ["B"]
    assert len(chat.resolve_lessons("1/12, 4/12 và 27/11", L)) == 2


def test_turns_resolved_from_ids_not_copied_words():
    s = chat.resolve_turns([
        {"text": "Em nói EC (có thể nghe nhầm).", "kind": "pupil", "turns": [{"lesson": "A", "turn": 1}]},
        {"text": "Em lập đúng AD.", "kind": "pupil", "turns": [{"lesson": "A", "turn": 99}]},  # mã không có
        {"text": "Buổi này có 5 lỗi.", "kind": "count", "turns": [{"lesson": "A", "turn": 4}]},
    ], {"A": SEGS})
    assert s[0]["turns"][0]["quote"] == "ec" and s[0]["turns"][0]["uncertain"] is True
    assert "nghe nhầm" in s[0]["text"]
    assert s[0]["turns"][0]["tutor_asked"] == "tỉ số nào bằng nhau em"  # lượt gia sư ngay trước
    assert s[1]["missing"] is True
    assert s[2]["turns"] == []  # ý đếm số không mang trích dẫn


def test_unsupported_claim_is_rewritten_then_dropped(monkeypatch):
    calls = {"answer": 0}

    async def fake(client, *, model, feature, system, prompt, **kw):
        if feature == "topi_chat_verify":
            # ý nói về lượt #1 bị chấm "no" ở cả hai vòng; ý về lượt #4 đúng
            verdicts = []
            for i, line in enumerate(l for l in prompt.splitlines() if l.startswith("Ý ")):
                n = int(line.split()[1].rstrip(":"))
                verdicts.append({"i": n, "supported": "no" if "BA" in line else "yes", "why": "x"})
            return {"verdicts": verdicts}
        calls["answer"] += 1
        return {"sentences": [
            {"text": "Em nói EC thay vì BA.", "kind": "pupil", "turns": [{"lesson": "A", "turn": 1}]},
            {"text": "Em lập đúng AD bằng năm phần tám nhân ba.", "kind": "pupil", "turns": [{"lesson": "A", "turn": 4}]},
            {"text": "Buổi này có 1 lượt sai.", "kind": "count"},
        ], "skills": ["H8.03"], "unsure": ""}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    out = asyncio.run(chat.answer(None, student_id="x", grade=8, question="Buổi 1/12 em sai gì?",
                                  lessons=[{"lesson_id": "A", "date": "2026-12-01", "topi": _topi(),
                                            "segments": SEGS}], read_mode="full"))
    assert calls["answer"] == 2  # viết lại một lần
    assert out["lessons_read"] == ["A"]
    assert "EC" not in out["answer"] and "AD" in out["answer"]  # ý chưa chứng minh bị bỏ
    assert out["citation_check"]["dropped"] == 1 and out["citation_check"]["retried"] is True
    assert [c["turn"] for c in out["citations"]] == [4]


def test_tutor_claims_need_turns_and_ids_never_shown():
    s = chat.resolve_turns([
        {"text": "Ở #2 bạn nói sai rồi.", "kind": "tutor", "turns": [{"lesson": "A", "turn": 2}]},
        {"text": "Bạn giải thích nhầm cạnh.", "kind": "tutor"},
        {"text": "Em nói EC.", "kind": "pupil", "turns": [{"lesson": "A", "turn": 1}]},
    ], {"A": SEGS})
    assert "#" not in s[0]["text"] and s[0]["turns"][0]["speaker"] == "tutor"
    assert s[1]["missing"] is True
    assert s[2]["text"].endswith("(bản ghi máy, lời ngắn nên có thể nghe nhầm).")


def test_uncited_sentence_quoting_words_must_be_proved():
    s = chat.resolve_turns([
        {"text": "H8.03 ở trạng thái “chưa tiến bộ”.", "kind": "status"},
        {"text": "Em có nói “nhân hai lăm”.", "kind": "note"},
    ], {"A": SEGS})
    assert s[0]["kind"] == "status" and not s[0]["missing"]
    assert s[1]["kind"] == "pupil" and s[1]["missing"] is True


def test_codes_become_names_and_dates():
    titles = {"H8.03": "Định lí Thalès trong tam giác (thuận, đảo); đường trung bình", "N8.07": "Phân tích đa thức thành nhân tử (đặt nhân tử chung)"}
    out = chat.humanize("Ở H8.03 em sai 5 lượt; phân tích đa thức thành nhân tử (N8.07) ổn; buổi G8-1208 em làm tốt.",
                        titles, {"G8-1208": "8/12"})
    assert "H8.03" not in out and "N8.07" not in out and "G8-1208" not in out
    assert "định lí Thalès trong tam giác" in out and "buổi 8/12" in out and "(" not in out


def test_follow_up_keeps_previous_lesson():
    L = [{"lesson_id": "A", "date": "2026-11-27"}, {"lesson_id": "D", "date": "2026-12-08"}]
    assert chat.resolve_lessons("vậy em có mắc lỗi gì không", L, previous=["D"]) == ["D"]
    assert chat.resolve_lessons("còn buổi đầu thì sao", L, previous=["D"]) == ["A"]


def test_problems_mode_reads_only_picked_problems_then_falls_back(monkeypatch):
    seen = []

    async def fake(client, *, model, feature, system, prompt, **kw):
        seen.append((feature, prompt))
        if feature == "topi_chat_select":
            return {"problems": [{"lesson": "A", "id": "P1-X1"}], "whole_lesson": False}
        if feature == "topi_chat_verify":
            # ý về lượt #1 chỉ đúng khi bản ghi đầy đủ đã được đọc
            full = any("BẢN GHI BUỔI A" in p for f, p in seen if f == "topi_chat")
            return {"verdicts": [{"i": 0, "supported": "yes" if full else "no", "why": "x"}]}
        return {"sentences": [{"text": "Em nói EC.", "kind": "pupil", "turns": [{"lesson": "A", "turn": 1}]}]}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    topi = _topi()
    topi["map"]["problems"][0].update({"start_seg": 3, "end_seg": 4})  # bài P1-X1 = lượt 3–4
    out = asyncio.run(chat.answer(None, student_id="x", grade=8, question="Buổi 1/12 em sai gì?",
                                  lessons=[{"lesson_id": "A", "date": "2026-12-01", "topi": topi, "segments": SEGS}]))
    first = next(p for f, p in seen if f == "topi_chat")
    assert "MỤC LỤC BUỔI A" in first and "LỜI NÓI ĐÃ CHỌN BUỔI A" in first and "BẢN GHI BUỔI A" not in first
    assert out["reading"]["mode"] == "problems" and out["reading"]["picked"] == ["P1-X1"]
    assert out["reading"]["fell_back"] is True and out["citation_check"]["dropped"] == 0
    assert out["reading"]["prompt_tokens_est"] > 0


# --- chế độ agent: mô hình tự đọc bằng công cụ, văn xuôi tự do, mã lượt [L1:T4] ---
from app.services.topi import chat_agent  # noqa: E402


def _agent_lessons():
    topi = _topi()
    topi["map"]["problems"][0].update({"start_seg": 0, "end_seg": 5, "topic": "Thalès"})
    return [{"lesson_id": "LESSON-A", "date": "2026-12-01", "topi": topi, "segments": SEGS}]


def test_agent_tools_hide_real_lesson_ids_and_search_without_accents():
    L = _agent_lessons()
    prof = profile.build("x", L, titles={"H8.03": "Định lí Thalès"})
    t = chat_agent.Tools(L, prof, {"H8.03": "Định lí Thalès"})
    assert "LESSON-A" not in t.run("get_profile", {}) and "L1" in t.run("list_lessons", {})
    hits = chat_agent.search(SEGS, "AD bang nam phan tam")
    assert 4 in [h["turn"] for h in hits] and [h["turn"] for h in hits] == sorted(h["turn"] for h in hits)  # không dấu; theo thời gian
    assert "[T4 " in t.run("read_turns", {"lesson": "L1", "from": 3, "to": 4}) and t.touched == ["LESSON-A"]
    assert '"turn":1' in t.run("skill_errors", {"skill": "H8.03"})
    assert t.run("read_turns", {"lesson": "L9"}).startswith("lỗi")
    assert t.run("no_such_tool", {}).startswith("lỗi")


def test_agent_sentences_take_marks_after_the_full_stop():
    s = chat_agent.split_sentences("Em lập đúng AD [L1:T4]. Ở bài sau em sai. [L1:T1] Bạn nên ôn lại tỉ số.")
    assert s == ["Em lập đúng AD [L1:T4].", "Ở bài sau em sai. [L1:T1]", "Bạn nên ôn lại tỉ số."]
    out = chat_agent.to_sentences("Bạn nói sai rồi [L1:T2]. Em lập đúng AD [L1:T4][L1:T5].", {"L1": "A"}, {"A": SEGS})
    assert out[0]["kind"] == "tutor" and out[1]["kind"] == "pupil"
    assert [t["turn"] for t in out[1]["turns"]] == [4, 5] and "[" not in out[1]["text"]
    # mô hình còn viết nhiều lượt trong một mã, hay một khoảng
    assert chat_agent.parse_mark("[L3:T75,T77]") == [("L3", 75), ("L3", 77)]
    assert chat_agent.parse_mark("[L3:T4-T5; L1:T9]") == [("L3", 4), ("L3", 5), ("L1", 9)]
    two = chat_agent.to_sentences("Em đáp AD [L1:T4,T5].", {"L1": "A"}, {"A": SEGS})
    assert [t["turn"] for t in two[0]["turns"]] == [4, 5] and "[" not in two[0]["text"]


def test_agent_mode_reads_with_tools_then_verifies(monkeypatch):
    seen = []

    async def fake(client, *, model, feature, system, prompt, **kw):
        seen.append((feature, prompt))
        if feature == "topi_chat_verify":
            # ý về lượt #1 chưa chứng minh; ý về #4 đúng; ý về #5 chỉ đúng một phần
            v = []
            for line in (l for l in prompt.splitlines() if l.startswith("Ý ")):
                i = int(line.split()[1].rstrip(":"))
                v.append({"i": i, "supported": "no" if "BA" in line else "partly" if "DC" in line else "yes", "why": "x"})
            return {"verdicts": v}
        assert feature == "topi_chat_agent"
        if "CÁC BƯỚC ĐÃ LÀM" not in prompt:
            return {"actions": [{"tool": "search_lesson", "args": {"lesson": "L1", "query": "ad"}},
                                {"tool": "read_turns", "args": {"lesson": "L1", "from": 0, "to": 5}}]}
        assert "[T4 0:00:33] HS: ad bằng năm phần tám nhân ba" in prompt  # kết quả công cụ quay về mô hình
        return {"answer": "Ở H8.03 em nói EC thay vì BA [L1:T1]. Em lập đúng AD bằng năm phần tám nhân ba [L1:T4]. "
                          "Em tính DC xong hẳn [L1:T5]. Buổi L1 em làm khá; bạn cho em luyện thêm tỉ số.",
                "skills": ["H8.03"]}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    out = asyncio.run(chat.answer(None, student_id="x", grade=8, question="Buổi 1/12 em sai gì?",
                                  lessons=_agent_lessons(), read_mode="agent"))
    assert set(out) >= {"answer", "citations", "lessons_read", "reading", "sentences", "citation_check"}
    assert out["reading"]["mode"] == "agent" and out["reading"]["calls"] == 5  # 2 bước + verify + viết lại + verify
    assert out["citation_check"]["retried"] is True
    assert [x["tool"] for x in out["reading"]["tools"]] == ["search_lesson", "read_turns"]
    assert out["lessons_read"] == ["LESSON-A"]
    a = out["answer"]
    assert "EC" not in a and "AD" in a and "(chưa chắc)" in a  # "no" bị bỏ, "partly" giữ lại với ghi chú
    assert "H8.03" not in a and "L1" not in a and "[" not in a and "buổi 1/12" in a
    c = out["citation_check"]
    assert (c["pupil_claims"], c["supported"], c["dropped"], c["unsure_kept"]) == (3, 1, 1, 1)
    assert [x["turn"] for x in out["citations"]] == [4, 5] and out["citations"][0]["lesson"] == "LESSON-A"


def test_agent_must_answer_on_the_last_step(monkeypatch):
    n = {"agent": 0}

    async def fake(client, *, model, feature, system, prompt, **kw):
        if feature == "topi_chat_verify":
            return {"verdicts": []}
        n["agent"] += 1
        if "bước cuối" in prompt:
            return {"answer": "Hồ sơ và bản ghi không cho thấy điều này."}
        return {"actions": [{"tool": "get_profile", "args": {}}]}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    out = asyncio.run(chat.answer(None, student_id="x", grade=8, question="Em có hay hỏi lại không?",
                                  lessons=_agent_lessons(), read_mode="agent"))
    assert n["agent"] == chat_agent.MAX_STEPS and out["answer"].startswith("Hồ sơ")
    assert out["citation_check"]["pupil_claims"] == 0 and out["reading"]["calls"] == chat_agent.MAX_STEPS


def test_agent_rewrite_fixes_unproved_claims(monkeypatch):
    seen = []

    async def fake(client, *, model, feature, system, prompt, **kw):
        seen.append(feature)
        if feature == "topi_chat_verify":
            return {"verdicts": [{"i": int(l.split()[1].rstrip(":")), "supported": "no" if "chắc chắn" in l else "yes",
                                  "why": "lời 1 từ"} for l in prompt.splitlines() if l.startswith("Ý ")]}
        if "BƯỚC KIỂM TRA" in prompt:
            assert "lời 1 từ" in prompt and "Em nói chắc chắn EC" in prompt  # lý do và bản nháp quay về mô hình
            return {"answer": "Bản ghi máy ghi em đáp EC (có thể nghe nhầm) [L1:T1]. Bạn nên hỏi lại em tỉ số."}
        return {"answer": "Em nói chắc chắn EC [L1:T1]. Bạn nên hỏi lại em tỉ số."}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    out = asyncio.run(chat.answer(None, student_id="x", grade=8, question="Buổi 1/12 em sai gì?",
                                  lessons=_agent_lessons(), read_mode="agent"))
    c = out["citation_check"]
    assert seen == ["topi_chat_agent", "topi_chat_verify", "topi_chat_agent", "topi_chat_verify"]
    assert c["retried"] is True and c["first_pass"] == {"pupil_claims": 1, "supported": 0}
    assert (c["pupil_claims"], c["supported"], c["dropped"]) == (1, 1, 0)
    assert out["answer"].startswith("Bản ghi máy ghi em đáp EC") and [x["turn"] for x in out["citations"]] == [1]


def test_verify_asks_again_for_a_skipped_sentence(monkeypatch):
    asked = []

    async def fake(client, *, model, feature, system, prompt, **kw):
        ids = [int(l.split()[1].rstrip(":")) for l in prompt.splitlines() if l.startswith("Ý ")]
        asked.append(ids)
        return {"verdicts": [{"i": i, "supported": "yes", "why": "x"} for i in ids if len(asked) > 1 or i == 0]}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    s = chat.resolve_turns([
        {"text": "Em nói EC.", "kind": "pupil", "turns": [{"lesson": "A", "turn": 1}]},
        {"text": "Em lập đúng AD.", "kind": "pupil", "turns": [{"lesson": "A", "turn": 4}]},
    ], {"A": SEGS})
    n = asyncio.run(chat.verify(None, "m", s, {"A": SEGS}))
    assert n == 2 and asked == [[0, 1], [0]]  # lần hai chỉ hỏi ý bị bỏ sót, đánh số lại từ 0
    assert [x["supported"] for x in s] == ["yes", "yes"]


def test_prose_style_in_full_mode(monkeypatch):
    seen = []

    async def fake(client, *, model, feature, system, prompt, **kw):
        seen.append((feature, prompt))
        if feature == "topi_chat_verify":
            return {"verdicts": [{"i": int(l.split()[1].rstrip(":")), "supported": "partly" if "chắc" in l else "yes",
                                  "why": "x"} for l in prompt.splitlines() if l.startswith("Ý ")]}
        assert feature == "topi_chat_prose" and system == chat.PROSE
        assert "LESSON-A" not in prompt and "[T4 0:00:33] HS:" in prompt and "[#" not in prompt
        if "BƯỚC KIỂM TRA" in prompt:
            return {"answer": "Em lập đúng AD [L1:T4]. Bạn cho em luyện thêm tỉ số."}
        return {"answer": "Em lập đúng AD [L1:T4]. Em chắc chắn hiểu hết [L1:T5]. Bạn cho em luyện thêm tỉ số."}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    out = asyncio.run(chat.answer(None, student_id="x", grade=8, question="Buổi 1/12 em sai gì?",
                                  lessons=_agent_lessons(), read_mode="full", style="prose"))
    c = out["citation_check"]
    assert out["reading"]["style"] == "prose" and c["retried"] is True
    assert c["first_pass"] == {"pupil_claims": 2, "supported": 1} and (c["pupil_claims"], c["supported"]) == (1, 1)
    assert out["answer"] == "Em lập đúng AD. Bạn cho em luyện thêm tỉ số."
    assert out["citations"][0]["lesson"] == "LESSON-A" and out["citations"][0]["turn"] == 4


def test_verify_numbers_sent_claims_from_zero(monkeypatch):
    """Ý về em đứng sau một câu nhận định: gửi đi là "Ý 0", kết quả i=0 gắn đúng vào ý đó."""
    async def fake(client, *, model, feature, system, prompt, **kw):
        assert [l.split(":")[0] for l in prompt.splitlines() if l.startswith("Ý ")] == ["Ý 0"]
        return {"verdicts": [{"i": 0, "supported": "yes", "why": "x"}]}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    s = chat.resolve_turns([{"text": "Bạn nên ôn tỉ số.", "kind": "note"},
                            {"text": "Em lập đúng AD.", "kind": "pupil", "turns": [{"lesson": "A", "turn": 4}]}], {"A": SEGS})
    assert asyncio.run(chat.verify(None, "m", s, {"A": SEGS})) == 1 and s[1]["supported"] == "yes"


def _prose_problems_run(monkeypatch, verdict):
    seen = []

    async def fake(client, *, model, feature, system, prompt, **kw):
        seen.append((feature, prompt))
        if feature == "topi_chat_select":
            return {"problems": [{"lesson": "LESSON-A", "id": "P1-X1"}], "whole_lesson": False}
        if feature == "topi_chat_verify":
            return {"verdicts": [{"i": 0, "supported": verdict, "why": "x"}]}
        return {"answer": "Em lập đúng AD [L1:T4]."}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    topi = _topi()
    topi["map"]["problems"][0].update({"start_seg": 3, "end_seg": 4})
    out = asyncio.run(chat.answer(None, student_id="x", grade=8, question="Buổi 1/12 em sai gì?", style="prose",
                                  lessons=[{"lesson_id": "LESSON-A", "date": "2026-12-01", "topi": topi, "segments": SEGS}]))
    return out, [f for f, _ in seen]


def test_prose_does_not_read_whole_lesson_for_a_not_sure_claim(monkeypatch):
    out, calls = _prose_problems_run(monkeypatch, "partly")
    assert out["reading"]["fell_back"] is False and "(chưa chắc)" in out["answer"]
    assert calls.count("topi_chat_prose") == 2  # nháp + viết lại, không đọc cả buổi


def test_no_whole_lesson_fallback_when_time_is_up(monkeypatch):
    monkeypatch.setattr(chat, "FALLBACK_AFTER_SEC", 0)
    monkeypatch.setattr(chat, "REWRITE_AFTER_SEC", 0)
    out, calls = _prose_problems_run(monkeypatch, "no")
    assert out["reading"]["fell_back"] is False and out["reading"]["fallback_skipped_for_time"] is True
    assert calls == ["topi_chat_select", "topi_chat_prose", "topi_chat_verify"]  # không viết lại, không lùi


def test_prose_keeps_line_breaks_and_bullets(monkeypatch):
    text = ("Buổi 1/12 em làm khá, còn vướng tỉ số.\n\n**Em còn vướng:**\n- Em nói EC thay vì BA [L1:T1].\n"
            "- Em lập đúng AD [L1:T4]. Phần DC em chưa xong [L1:T5].\n\nBuổi sau: ôn lại tỉ số.")
    pairs = chat_agent.split_with_breaks(text)
    assert [s for _, s in pairs] == ["\n\n", "\n", "\n", " ", "\n\n", " "]
    assert pairs[1][0] == "Em còn vướng:" and pairs[2][0].startswith("• Em nói EC")

    async def fake(client, *, model, feature, system, prompt, **kw):
        if feature == "topi_chat_verify":  # ý về EC sai, các ý khác đúng
            return {"verdicts": [{"i": int(l.split()[1].rstrip(":")), "supported": "no" if "EC" in l else "yes", "why": "x"}
                                 for l in prompt.splitlines() if l.startswith("Ý ")]}
        return {"answer": text}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    monkeypatch.setattr(chat, "REWRITE_AFTER_SEC", 0)
    out = asyncio.run(chat.answer(None, student_id="x", grade=8, question="Buổi 1/12 em sai gì?",
                                  lessons=_agent_lessons(), read_mode="full", style="prose"))
    assert out["answer"] == ("Buổi 1/12 em làm khá, còn vướng tỉ số.\n\nEm còn vướng:\n"
                             "• Em lập đúng AD. Phần DC em chưa xong.\n\nBuổi sau: ôn lại tỉ số.")
