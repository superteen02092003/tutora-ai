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


def test_verify_numbers_sent_claims_from_zero(monkeypatch):
    """Ý về em đứng sau một câu nhận định: gửi đi là "Ý 0", kết quả i=0 gắn đúng vào ý đó."""
    async def fake(client, *, model, feature, system, prompt, **kw):
        assert [l.split(":")[0] for l in prompt.splitlines() if l.startswith("Ý ")] == ["Ý 0"]
        return {"verdicts": [{"i": 0, "supported": "yes", "why": "x"}]}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    s = chat.resolve_turns([{"text": "Bạn nên ôn tỉ số.", "kind": "note"},
                            {"text": "Em lập đúng AD.", "kind": "pupil", "turns": [{"lesson": "A", "turn": 4}]}], {"A": SEGS})
    assert asyncio.run(chat.verify(None, "m", s, {"A": SEGS})) == 1 and s[1]["supported"] == "yes"
