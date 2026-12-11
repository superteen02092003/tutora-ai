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


def test_citations_fixed_dropped_and_marked():
    cites = [
        {"lesson": "A", "t": "0:00:33", "quote": "ad bằng năm phần tám nhân ba"},
        {"lesson": "A", "t": "1:00:00", "quote": "dc bằng hai phẩy năm"},       # giờ sai → sửa
        {"lesson": "A", "t": "0:00:12", "quote": "tutor_asked: x; quote: ec"},  # gộp → tách; lời ngắn
        {"lesson": "A", "t": "0:00:12", "quote": "câu không có"},               # bỏ
    ]
    kept, st = chat.check_citations(cites, {"A": SEGS})
    assert (st["ok"], st["time_fixed"], st["dropped"], st["uncertain"]) == (2, 1, 1, 1)
    assert kept[1]["t"] == "0:00:40" and kept[1]["t_was"] == "1:00:00"
    short = kept[2]
    assert short["quote"] == "ec" and short["uncertain"] is True
    assert short["tutor_asked"] == "tỉ số nào bằng nhau em"  # lấy từ bản ghi, không từ mô hình


def test_answer_with_fake_model(monkeypatch):
    seen = {}

    async def fake(client, *, model, feature, system, prompt, **kw):
        seen["prompt"] = prompt
        return {"answer": "Em còn nhầm cạnh.", "skills": ["H8.03"], "unsure": "",
                "citations": [{"lesson": "A", "t": "0:00:12", "quote": "ec"}]}

    monkeypatch.setattr("app.services.topi.chat.generate_json", fake)
    out = asyncio.run(chat.answer(None, student_id="x", grade=8, question="Em sai gì?",
                                  lessons=[{"lesson_id": "A", "date": "2026-12-01", "topi": _topi(),
                                            "segments": SEGS}], focus_lesson_id="A"))
    assert out["citations"][0]["uncertain"] is True
    assert "SỐ ĐẾM TÍNH SẴN" in seen["prompt"] and "BẢN GHI BUỔI A" in seen["prompt"]
    assert "H8.03" in seen["prompt"]


def test_short_quote_matches_whole_words_and_nearest_time():
    segs = [_seg(5, "tutor", "bông hoa này"), _seg(50, "tutor", "gọi tên tam giác"), _seg(52, "student", "oa"),
            _seg(58, "tutor", "oa à")]
    kept, st = chat.check_citations([{"lesson": "A", "t": "0:00:53", "quote": "oa"}], {"A": segs})
    assert kept[0]["t"] == "0:00:52" and kept[0]["speaker"] == "student" and kept[0]["uncertain"] is True
