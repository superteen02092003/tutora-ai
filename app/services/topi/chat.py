"""Topi chat: trả lời câu hỏi của gia sư về MỘT học sinh qua nhiều buổi.

Nguồn: hồ sơ học sinh (profile.build), bản đồ kỹ năng của lớp, và — khi câu hỏi về một buổi —
bản ghi của buổi đó. Không bao giờ nạp mọi bản ghi.

Cách làm (chấm 2026-12-11, toptutor-main 10-session-analysis; mẫu "trích theo mã đoạn" như Citations API):
- buổi được hỏi do code nhận từ câu hỏi ("4/12", "buổi gần nhất", "buổi đầu", "buổi thứ 3") hoặc nơi mở chat; tối đa 2 bản ghi;
- mỗi lượt nói trong bản ghi có mã [#n]; mô hình trả câu trả lời theo TỪNG Ý, ý về em kèm mã lượt, không chép lời;
- code lấy nguyên văn, mốc giờ, câu gia sư hỏi trước của mỗi lượt; lời học sinh dưới 3 từ đánh dấu "uncertain";
- số đếm và trạng thái tính sẵn từ hồ sơ; ý đếm số / trạng thái không kèm trích dẫn;
- một lượt kiểm tra riêng xem mỗi ý về em có được các lượt trích chứng minh không; ý chưa được chứng minh
  thì viết lại một lần, còn sai thì bỏ khỏi câu trả lời.
Câu trả lời chỉ cho gia sư, không gửi phụ huynh.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from . import profile as P
from . import skill_map
from .llm import generate_json

log = logging.getLogger("uvicorn.error")  # hiện cùng log của uvicorn

STATUS_VI = {"improving": "đang tiến bộ", "not_yet": "chưa tiến bộ", "once": "lỗi ở 1 buổi",
             "no_errors": "chưa thấy lỗi", "unclear": "chưa đủ bằng chứng"}

SYSTEM = """Bạn là Topi, trợ lý của gia sư toán. Trả lời câu hỏi của gia sư về MỘT học sinh, CHỈ dựa trên các nguồn được đưa:
1. HỒ SƠ HỌC SINH: mỗi kỹ năng có tên, trạng thái (code tính, quy tắc chặt) và số đếm từng buổi ("by_lesson"): "solo_right_all" = mọi lượt em tự làm đúng; "solo_right_3plus_words" = phần trong đó có lời đáp từ 3 từ; "errors" = lượt sai; "unfinished" = lượt chưa trọn. Với buổi đang đọc, "evidence" cho mã lượt "turn" của các lượt sai/đúng tiêu biểu (lời nói xem trong bản ghi).
2. SỐ ĐẾM TÍNH SẴN: dùng đúng các số này, không tự cộng.
3. Khi có bản ghi: BẢN ĐỒ KỸ NĂNG (mã và tên). Hồ sơ chỉ chứa những kỹ năng Topi đã phát hiện.
4. Có thể có BẢN GHI của 1–2 buổi: mỗi lượt có mã [#n], mốc giờ, người nói (GS = gia sư, HS = học sinh). Máy chép, có thể nghe nhầm, nhất là lời ngắn.
Quy tắc:
- Trả lời thẳng câu hỏi, văn xuôi ngắn như đồng nghiệp nhắn tin: 2–4 ý, tổng tối đa khoảng 90 từ (câu hỏi đếm số: 120 từ). Không gạch đầu dòng, tiêu đề, bảng. Chỉ 1–2 điều quan trọng nhất; không đọc lại cả hồ sơ.
- Mỗi ý là một câu, có loại:
  "pupil" = điều em đã nói/làm/sai ở một lượt cụ thể → BẮT BUỘC kèm mã lượt chứng minh trực tiếp ("turns": [{"lesson": "mã buổi", "turn": n}]), tối đa 3 lượt, và câu chỉ được nói đúng điều các lượt đó cho thấy;
  "tutor" = điều gia sư đã nói/làm ở một lượt cụ thể (ví dụ một lời giải thích sai) → BẮT BUỘC kèm mã lượt như "pupil";
  "count" = số đếm từ SỐ ĐẾM TÍNH SẴN hoặc hồ sơ → không kèm lượt;
  "status" = trạng thái kỹ năng từ hồ sơ → không kèm lượt;
  "note" = giới hạn của dữ liệu, gợi ý hỏi tiếp → không kèm lượt.
- Không khẳng định chắc lời học sinh 1–2 từ: viết "bản ghi máy ghi … (có thể nghe nhầm)".
- Đúng thứ tự thời gian: câu gia sư hỏi đứng TRƯỚC lời em trả lời; không lấy lời giải thích sau đó làm câu hỏi.
- Dùng đúng trạng thái; không tự nâng. Số đếm là số LƯỢT, không phải số bài. "lỗi ở 1 buổi" và "chưa đủ bằng chứng" không phải lỗ hổng.
- Bản ghi cho thấy kỹ năng không có trong hồ sơ: gọi đúng mã theo BẢN ĐỒ KỸ NĂNG và nói Topi chưa ghi kỹ năng này.
- Không có trong nguồn: một ý "note" nói "hồ sơ và bản ghi không cho thấy điều này". Không đoán.
- Tiếng Việt, gọi học sinh là "em". Không nêu tên người. Câu trả lời chỉ cho gia sư.
- Người đọc chính là gia sư đã dạy buổi đó: luôn gọi là "bạn" ("bạn đã nhắc…", "khi bạn hỏi…"), KHÔNG viết "gia sư" khi nói việc gia sư đã làm.
- Gia sư muốn NGHE hoặc xin gửi audio một đoạn: app phát được audio từ mốc giờ của mỗi lượt trích. Trả lời một ý "note" ngắn: "Bạn bấm vào mốc giờ ở phần nguồn bên dưới để nghe đoạn đó." và một ý "pupil"/"tutor" trích lại đúng lượt gia sư muốn nghe (theo câu trả lời trước). Không nói là không có audio.
- KHÔNG viết mã kỹ năng (H8.03, N7.04…) hay mã buổi: gọi kỹ năng bằng tên ngắn dễ hiểu ("định lí Thalès", "phân tích đa thức thành nhân tử") và gọi buổi bằng ngày ("buổi 8/12").
- Có thể có CÁC LƯỢT HỎI ĐÁP TRƯỚC trong cuộc chat: câu hỏi mới nối tiếp câu trước ("vậy…", "còn…", "buổi đó…") thì hiểu theo câu trước, kể cả buổi đang nói tới.
Không viết mã lượt (#n) trong câu; mã lượt chỉ để trong "turns".
Trả về JSON: {"sentences": [{"text": "câu", "kind": "pupil|tutor|count|status|note", "turns": [{"lesson": "mã buổi", "turn": 12}]}], "skills": ["mã"], "unsure": "điều không chắc, hoặc \\"\\""}"""

VERIFY = """Bạn kiểm tra một câu trả lời về học sinh có ĐÚNG với các lượt nói được trích không. Với mỗi ý, bạn được đưa câu và các lượt trích, mỗi lượt kèm 2 lượt trước và 2 lượt sau (đúng thứ tự thời gian; lượt trích có dấu >>).
Một lượt trích chỉ có 1–2 từ là lời ngắn, máy hay nghe nhầm: câu khẳng định chắc lời đó mà không nói "có thể nghe nhầm" thì chấm "partly".
Chấm từng ý:
"yes" = các lượt trích cho thấy đúng điều câu nói;
"partly" = có liên quan nhưng câu nói quá (thêm chi tiết không có, khẳng định chắc lời 1–2 từ có thể nghe nhầm, đảo thứ tự hỏi–đáp, gán lời gia sư cho em);
"no" = các lượt không cho thấy điều câu nói.
Trả về JSON: {"verdicts": [{"i": 0, "supported": "yes|partly|no", "why": "một câu ngắn"}]}"""

PROSE = """Bạn là Topi, trợ lý của gia sư toán. Trả lời câu hỏi của gia sư về MỘT học sinh, CHỈ dựa trên các nguồn được đưa:
1. HỒ SƠ HỌC SINH: mỗi kỹ năng có tên, trạng thái (code tính, quy tắc chặt) và số đếm từng buổi ("by_lesson"): "solo_right_all" = mọi lượt em tự làm đúng; "solo_right_3plus_words" = phần trong đó có lời đáp từ 3 từ; "errors" = lượt sai; "unfinished" = lượt chưa trọn. Với buổi đang đọc, "evidence" cho mã lượt "turn" của các lượt sai/đúng tiêu biểu.
2. SỐ ĐẾM TÍNH SẴN: dùng đúng các số này, không tự cộng. Số đếm là số LƯỢT, không phải số bài.
3. Khi có bản ghi: BẢN ĐỒ KỸ NĂNG (mã và tên). Hồ sơ chỉ chứa những kỹ năng Topi đã phát hiện; bản ghi cho thấy kỹ năng khác thì nói Topi chưa ghi kỹ năng này.
4. Có thể có lời nói của 1–2 buổi (L1, L2… là mã buổi): mỗi lượt có mã [Tn], mốc giờ, người nói (GS = gia sư, HS = học sinh). Máy chép, có thể nghe nhầm, nhất là lời ngắn. Câu gia sư hỏi đứng TRƯỚC lời em đáp.
CÂU TRẢ LỜI:
- Lời tự nhiên như đồng nghiệp nhắn tin, dài vừa với câu hỏi.
- Trình bày dễ đọc trên điện thoại, xuống dòng bằng \\n. Câu hỏi hẹp (một chỗ, một con số): 1–3 câu liền, không gạch đầu dòng. Câu hỏi rộng (cả buổi, nhiều vấn đề, tiến bộ): câu đầu trả lời thẳng; rồi mỗi ý một dòng bắt đầu bằng "• ", mỗi ý 1–2 câu ngắn; có thể nhóm ý dưới một dòng ngắn kết thúc bằng dấu hai chấm (ví dụ "Em còn vướng:"); để một dòng trống giữa các nhóm; cuối cùng một dòng gợi ý cho buổi sau nếu hợp. Không dùng markdown (**, #), không bảng. Tối đa khoảng 150 từ; chỉ những điều quan trọng nhất, không đọc lại cả hồ sơ.
- LUẬT CỨNG: mỗi câu nói học sinh hoặc gia sư ĐÃ nói/làm/sai gì ở một chỗ cụ thể phải kèm mã lượt chứng minh, đặt trước dấu chấm, ví dụ: "Em nêu sai tỉ số [L2:T145]." (tối đa 3 mã một câu). Chỉ nói đúng điều các lượt đó cho thấy. Lời em 1–2 từ: nói "bản ghi máy ghi … (có thể nghe nhầm)". Dẫn lời ai đó (trong ngoặc kép) thì phải có mã lượt.
- Nhận định, giải thích, gợi ý của bạn và số đếm/trạng thái từ hồ sơ: không cần mã lượt. Dùng đúng trạng thái, không tự nâng; "lỗi ở 1 buổi" và "chưa đủ bằng chứng" không phải lỗ hổng.
- Không có trong nguồn: nói thẳng hồ sơ và bản ghi không cho thấy. Không đoán. Sửa tiền đề sai của câu hỏi nếu có.
- Không viết mã kỹ năng (H8.03…) hay mã buổi (L2) trong câu: gọi kỹ năng bằng tên ngắn, gọi buổi bằng ngày ("buổi 8/12").
- Tiếng Việt, xưng "bạn" với gia sư, gọi học sinh là "em". Không nêu tên người. Câu trả lời chỉ cho gia sư.
- Câu hỏi nối tiếp lượt hỏi đáp trước ("vậy…", "còn…", "buổi đó…") thì hiểu theo câu trước.
- Gia sư muốn NGHE audio một đoạn: nói bấm vào mốc giờ ở phần nguồn bên dưới, và trích lại đúng lượt đó.
Trả về JSON: {"answer": "câu trả lời", "skills": ["mã kỹ năng nói tới"]}"""


def join_answer(sentences: list[dict], kept: list[dict]) -> str:
    """Nối các câu giữ lại theo chỗ ngắt gốc ("sep": " ", "\\n", "\\n\\n"); câu bị bỏ chuyển chỗ xuống dòng
    của nó cho câu giữ lại đứng trước, để bố cục không dính vào nhau."""
    out, rank = [], {" ": 0, "\n": 1, "\n\n": 2}
    for x in sentences:
        sep = x.get("sep", " ")
        if any(x is k for k in kept):
            out.append([x["text"], sep])
        elif out and rank.get(sep, 0) > rank.get(out[-1][1], 0):
            out[-1][1] = sep
    if not out:  # mọi câu bị bỏ: kept là câu báo "chưa tìm được lượt nói nào"
        return " ".join(x["text"] for x in kept)
    return "".join(t + sep for t, sep in out).strip()


def lesson_aliases(lessons: list[dict]) -> dict[str, str]:
    """L1, L2… theo ngày → mã buổi thật: mã ngắn để mô hình trích, mã thật không lộ ra."""
    order = sorted(lessons, key=lambda L: L.get("date") or "")
    return {f"L{k + 1}": L["lesson_id"] for k, L in enumerate(order)}


def hide_ids(text: str, alias: dict[str, str]) -> str:
    """Mã buổi thật → L1, L2…; mã lượt [#n → [Tn (dạng trích của văn xuôi)."""
    for a, lid in sorted(alias.items(), key=lambda x: -len(x[1])):
        text = text.replace(lid, a)
    return re.sub(r"\[#(\d+) ", r"[T\1 ", text)


def latest(timeline: list[dict]) -> str | None:
    if not timeline:
        return None
    e = timeline[-1]
    return (f"{e['date']}: {e.get('solo_right', 0)} lượt tự làm đúng (trong đó {e.get('solo_strong', 0)} "
            f"lượt có lời đáp từ 3 từ), {e['errors']} lỗi, {e.get('unfinished', 0)} lượt chưa trọn")


def counts(profile: dict) -> dict:
    """Tổng tính sẵn để mô hình không phải tự cộng."""
    keys = ("solo_right", "solo_strong", "errors", "unfinished")
    by_lesson: dict[str, dict] = {}
    by_skill: dict[str, dict] = {}
    for node, sk in profile["skills"].items():
        tot = {k: 0 for k in keys}
        for e in sk["timeline"]:
            L = by_lesson.setdefault(e["lesson"], {"date": e["date"], "skills": [], **{k: 0 for k in keys}})
            L["skills"].append(node)
            for k in keys:
                L[k] += e.get(k, 0)
                tot[k] += e.get(k, 0)
        by_skill[node] = {"total": tot, "lessons": len(sk["timeline"])}
    return {"note": "solo_right = mọi lượt tự làm đúng; solo_strong = phần có lời đáp từ 3 từ; đếm lượt, không đếm bài",
            "by_lesson": by_lesson, "by_skill": by_skill}


def compact(profile: dict, read: list[str] | None = None) -> dict:
    """Hồ sơ gửi cho mô hình, gọn: mọi kỹ năng với trạng thái và số đếm từng buổi; bằng chứng (lượt,
    lời trích) chỉ cho các buổi đang đọc. Gửi kèm mỗi lượt gọi nên mỗi token đều tính nhiều lần."""
    read = set(read or [])
    out = {"lessons": [f"{x['lesson']} ({x['date']})" for x in profile["lessons"]], "skills": []}
    for node, sk in profile["skills"].items():
        row = {"skill": node, "title": short_name(sk.get("title")), "status": STATUS_VI.get(sk["status"], sk["status"]),
               "by_lesson": []}
        for e in sk["timeline"]:
            item = {"lesson": e["lesson"], "solo_right_all": e.get("solo_right", 0),
                    "solo_right_3plus_words": e.get("solo_strong", 0), "errors": e["errors"],
                    "unfinished": e.get("unfinished", 0)}
            if e.get("role"):
                item["role"] = e["role"]
            if e["lesson"] in read:
                item["evidence"] = ([{"turn": m.get("seg"), "wrong": m.get("what_wrong")} for m in e["error_moments"]]
                                    + [{"turn": m.get("seg"), "solo_right": True} for m in e["solo_moments"]])
            row["by_lesson"].append(item)
        if sk.get("corrections"):
            row["tutor_corrections"] = sk["corrections"]
        out["skills"].append(row)
    return out


TURN_WINDOW = 2
# Backend chờ tutora-ai tối đa 90 giây (Tutora-Backend TopiChatClient). Một câu hỏi rộng từng chạy đủ 9 lượt gọi,
# 104 giây, và app báo lỗi (máy ảo, 2026-12-12): quá các mốc này thì không lùi về cả buổi / không viết lại.
FALLBACK_AFTER_SEC = 40
REWRITE_AFTER_SEC = 60
CITED = ("pupil", "tutor")  # ý phải có lượt trích chứng minh
MAX_TRANSCRIPTS = 2


def resolve_lessons(question: str, lessons: list[dict], focus: str | None = None,
                    previous: list[str] | None = None,
                    skills_by_lesson: dict[str, set[str]] | None = None) -> list[str]:
    """Buổi gia sư nhắc trong câu hỏi; nơi mở chat (focus) đứng đầu. Tối đa MAX_TRANSCRIPTS."""
    order = sorted(lessons, key=lambda L: L.get("date") or "")
    ids = [L["lesson_id"] for L in order]
    q = (question or "").lower()
    out: list[str] = []

    def add(lid: str | None) -> None:
        if lid and lid in ids and lid not in out:
            out.append(lid)

    add(focus)
    for d, m in re.findall(r"(?<!\d)(\d{1,2})\s*[/.-]\s*(\d{1,2})(?!\d)", q) + re.findall(r"ngày\s*(\d{1,2})\s*tháng\s*(\d{1,2})", q):
        for L in order:
            date = L.get("date") or ""
            if len(date) >= 10 and int(date[8:10]) == int(d) and int(date[5:7]) == int(m):
                add(L["lesson_id"])
    if re.search(r"hôm nay|buổi này", q) and ids:
        add(focus or ids[-1])
    if re.search(r"(?<!các )buổi (gần nhất|cuối|vừa rồi|mới nhất)", q) and ids:
        add(ids[-1])
    if re.search(r"buổi (đầu tiên|đầu)\b", q) and ids:
        add(ids[0])
    if re.search(r"buổi trước", q) and ids:
        base = ids.index(focus) if focus in ids else len(ids)
        if base - 1 >= 0:
            add(ids[base - 1])
    for n in re.findall(r"buổi thứ\s*(\d+)", q):
        if 1 <= int(n) <= len(ids):
            add(ids[int(n) - 1])
    # Câu so sánh ("so với buổi đầu", "có bớt…", "tiến bộ") mà chỉ nhắc một buổi: đọc thêm buổi GẦN NHẤT CÓ
    # CÙNG KỸ NĂNG (buổi gần nhất có thể là chủ đề khác, không có gì để so).
    if len(out) == 1 and re.search(r"so với|bớt|tiến bộ|khác gì|hơn trước", q):
        mine = (skills_by_lesson or {}).get(out[0], set())
        same = [lid for lid in ids if lid != out[0] and mine & (skills_by_lesson or {}).get(lid, set())]
        if same:
            add(same[-1])
    if not out and previous:  # câu nối tiếp không nhắc buổi nào: giữ buổi của câu trước
        for lid in previous:
            add(lid)
    return out[:MAX_TRANSCRIPTS]


def short_name(title: str | None) -> str:
    t = (title or "").split(";")[0].split("(")[0].strip()
    return t[:1].lower() + t[1:] if t else ""


def dm(date: str | None) -> str:
    return f"{int(date[8:10])}/{int(date[5:7])}" if date and len(date) >= 10 else ""


def humanize(text: str, titles: dict[str, str], dates: dict[str, str]) -> str:
    """Mã kỹ năng → tên ngắn; mã buổi → ngày. Gia sư không đọc mã (Khanh, 2026-12-11)."""
    code = r"[A-Z]\d{1,2}\.\d{2}"
    text = re.sub(rf"\s*\((?:{code})(?:\s*[,/;và]+\s*{code})*\)", "", text)  # "(N8.07)", "(T6.01, T8.01)"
    text = re.sub(code, lambda m: short_name(titles.get(m.group(0))) or "kỹ năng này", text)
    for lid, d in dates.items():
        if d:
            text = re.sub(rf"(buổi\s+)?(?<![\w-]){re.escape(lid)}(?![\w-])", lambda m: f"buổi {d}", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def history_text(history: list[dict] | None) -> str:
    rows = []
    for h in (history or [])[-3:]:
        q, a = str(h.get("question", "")).strip(), str(h.get("answer", "")).strip()
        if q and a:
            rows.append(f"Gia sư: {q}\nTopi: {a}")
    return "\n\n".join(rows)


def transcript_text(lesson_id: str, segs: list[dict]) -> str:
    return "\n".join(f"[#{i} {P.clock(s.get('start', 0))}] {'GS' if s.get('speaker') == 'tutor' else 'HS'}: {s.get('text', '')}"
                     for i, s in enumerate(segs))


def turn_info(segs: list[dict], i: int) -> dict:
    s = segs[i]
    out = {"turn": i, "t": P.clock(s.get("start", 0)), "seconds": int(s.get("start", 0)),
           "speaker": s.get("speaker"), "quote": s.get("text", "")}
    if s.get("speaker") != "tutor":
        out["tutor_asked"] = P.tutor_before(segs, i) or ""
        if P.words(s.get("text", "")) < P.MIN_SOLO_WORDS:
            out["uncertain"] = True
    return out


def quotes_words(text: str) -> bool:
    """Câu có dẫn lời (trong ngoặc kép) khác tên trạng thái hồ sơ."""
    names = {v.lower() for v in STATUS_VI.values()}
    return any(q.strip().lower() not in names for q in re.findall(r"[“\"]([^”\"]{2,})[”\"]", text))


def resolve_turns(sentences: list[dict], transcripts: dict[str, list[dict]]) -> list[dict]:
    """Gắn nguyên văn cho từng mã lượt; bỏ mã không tồn tại. Ý 'pupil' không còn lượt nào → missing."""
    out = []
    for x in sentences if isinstance(sentences, list) else []:
        if not isinstance(x, dict) or not str(x.get("text", "")).strip():
            continue
        kind = x.get("kind") if x.get("kind") in ("pupil", "tutor", "count", "status", "note") else "note"
        turns = []
        if kind in CITED:
            for t in x.get("turns") or []:
                try:
                    lid, n = str(t.get("lesson")), int(t.get("turn"))
                except (TypeError, ValueError, AttributeError):
                    continue
                segs = transcripts.get(lid) or []
                if 0 <= n < len(segs):
                    turns.append({"lesson": lid, **turn_info(segs, n)})
        text = re.sub(r"\s*\(?(?:ở|tại|lượt)?\s*#\d+\)?", "", str(x["text"])).strip()  # mã lượt không lộ ra
        if kind not in CITED and quotes_words(text):
            kind = "pupil"  # ý không trích dẫn mà dẫn lời ai đó: phải có lượt chứng minh
        turns = turns[:3]
        if kind == "pupil" and turns and all(t.get("uncertain") for t in turns) and "nghe nhầm" not in text:
            text = text.rstrip(".") + " (bản ghi máy, lời ngắn nên có thể nghe nhầm)."
        out.append({"text": text, "kind": kind, "turns": turns, "missing": kind in CITED and not turns})
    return out


def to_check(sentences: list[dict], only: set[int] | None = None) -> list[int]:
    """Vị trí (trong sentences) của các ý gửi đi kiểm tra, theo thứ tự gửi."""
    return [i for i, x in enumerate(sentences)
            if x["kind"] in CITED and not x["missing"] and (only is None or i in only)]


def verify_block(sentences: list[dict], transcripts: dict[str, list[dict]], only: set[int] | None = None) -> str:
    """Các ý đánh số 0, 1, 2… theo thứ tự gửi, không theo vị trí trong câu trả lời: mô hình kiểm tra hay tự
    đánh lại từ 0, nên số khác thứ tự làm kết quả gắn nhầm câu (thấy 2026-12-12: "Ý 1" được trả về là i=0)."""
    parts = []
    for k, i in enumerate(to_check(sentences, only)):
        x = sentences[i]
        lines = [f"Ý {k}: {x['text']}"]
        for t in x["turns"]:
            segs = transcripts[t["lesson"]]
            lo, hi = max(0, t["turn"] - TURN_WINDOW), min(len(segs), t["turn"] + TURN_WINDOW + 1)
            lines.append(f"  Buổi {t['lesson']}:")
            for j in range(lo, hi):
                s = segs[j]
                mark = ">>" if j == t["turn"] else "  "
                lines.append(f"  {mark}[#{j} {P.clock(s.get('start', 0))}] {'GS' if s.get('speaker') == 'tutor' else 'HS'}: {s.get('text', '')}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


async def verify(client, model: str, sentences: list[dict], transcripts: dict[str, list[dict]]) -> int:
    """Ghi 'supported' (yes|partly|no) và 'why' vào từng ý 'pupil'/'tutor'. Ý thiếu lượt: 'no'.
    Mô hình kiểm tra đôi khi bỏ sót một ý (H03, H04 ngày 2026-12-12): hỏi lại một lần riêng các ý đó,
    rồi mới coi là chưa chứng minh. Trả số lượt gọi mô hình."""
    for x in sentences:
        if x["kind"] in CITED and x["missing"]:
            x["supported"], x["why"] = "no", "không có lượt trích"
    calls = 0
    todo: set[int] | None = None
    for _ in range(2):
        block = verify_block(sentences, transcripts, todo)
        if not block:
            break
        calls += 1
        sent = to_check(sentences, todo)
        res = await generate_json(client, model=model, feature="topi_chat_verify", system=VERIFY, prompt=block)
        for v in (res or {}).get("verdicts", []) if isinstance(res, dict) else []:
            try:
                k = int(v.get("i"))
            except (TypeError, ValueError):
                continue
            if 0 <= k < len(sent):
                i = sent[k]
                sentences[i]["supported"] = v.get("supported") if v.get("supported") in ("yes", "partly", "no") else "no"
                sentences[i]["why"] = v.get("why", "")
        todo = {i for i, x in enumerate(sentences) if x["kind"] in CITED and not x["missing"] and "supported" not in x}
        if not todo:
            break
    for x in sentences:  # ý vẫn không được chấm coi như chưa chứng minh
        if x["kind"] in CITED and "supported" not in x:
            x["supported"], x["why"] = "no", "không được kiểm tra"
    return calls


def bad(sentences: list[dict]) -> list[dict]:
    return [x for x in sentences if x["kind"] in CITED and x.get("supported") != "yes"]


def skill_titles(grade: int | None) -> dict[str, str]:
    return {n["id"]: n["name_vi"] for n in skill_map.for_grade(grade)}


SELECT = """Bạn chọn những BÀI TOÁN trong MỤC LỤC của buổi học cần đọc lời nói để trả lời câu hỏi của gia sư về học sinh.
Mỗi bài có mã, chủ đề, kỹ năng, khoảng thời gian và số lượt em sai. Chọn ít nhất có thể nhưng đủ: tối đa 4 bài.
- Câu hỏi về một lỗi, một kỹ năng, một chỗ cụ thể: chọn các bài có kỹ năng hoặc chủ đề đó (ưu tiên bài em sai).
- Câu hỏi tổng quan mà mục lục đã đủ (buổi học gì, có mấy bài): "problems" để trống.
- Câu hỏi cần xem khắp buổi mà không đoán được bài nào (ví dụ thái độ, mệt, tập trung, lỗi của gia sư): "whole_lesson": true.
Trả về JSON: {"problems": [{"lesson": "mã buổi", "id": "mã bài"}], "whole_lesson": false}"""


def outline(topi: dict, segs: list[dict], titles: dict[str, str]) -> list[dict]:
    """Mục lục buổi từ kết quả Topi v2: mỗi bài một dòng (chủ đề, kỹ năng, khoảng lượt, số lượt em sai)."""
    errs: dict[str, int] = {}
    for pid, ch in (topi.get("chains") or {}).items():
        errs[pid] = sum(1 for x in ch.get("chain", []) if x.get("actor") == "pupil" and x.get("correct") is False)
    out = []
    for p in (topi.get("map") or {}).get("problems", []):
        a, b = p.get("start_seg"), p.get("end_seg")
        if not isinstance(a, int) or not isinstance(b, int):
            continue
        a, b = max(0, a), min(len(segs) - 1, b)
        out.append({"id": p.get("id"), "topic": p.get("topic"), "skill": p.get("skill_node"),
                    "skill_name": short_name(titles.get(p.get("skill_node") or "")), "phase": p.get("phase"),
                    "from": P.clock(segs[a].get("start", 0)) if segs else None,
                    "to": P.clock(segs[b].get("start", 0)) if segs else None,
                    "turns": [a, b], "pupil_errors": errs.get(p.get("id"), 0)})
    return out


def turns_text(lesson_id: str, segs: list[dict], idx: list[int]) -> str:
    lines, last = [], None
    for i in idx:
        if last is not None and i > last + 1:
            lines.append("  …")
        s = segs[i]
        lines.append(f"[#{i} {P.clock(s.get('start', 0))}] {'GS' if s.get('speaker') == 'tutor' else 'HS'}: {s.get('text', '')}")
        last = i
    return "\n".join(lines)


def problem_turns(outl: list[dict], ids: set[str], n: int, margin: int = 2) -> list[int]:
    keep: set[int] = set()
    for o in outl:
        if o["id"] in ids:
            keep.update(range(max(0, o["turns"][0] - margin), min(n, o["turns"][1] + margin + 1)))
    return sorted(keep)


async def answer(client, *, student_id: str, grade: int | None, question: str, lessons: list[dict],
                 focus_lesson_id: str | None = None, corrections: list[dict] | None = None,
                 history: list[dict] | None = None, model: str = "gpt-6-luna",
                 read_mode: str = "problems", style: str = "typed") -> dict:
    """read_mode: "problems" = đọc mục lục buổi và lời nói của các bài liên quan (lùi về cả buổi khi
    không chứng minh được); "full" = đọc cả bản ghi của buổi được hỏi; "agent" = mô hình tự đọc bằng
    công cụ rồi viết văn xuôi tự do (chat_agent.py).
    style (problems, full): "typed" = các ý có loại (SYSTEM); "prose" = văn xuôi tự do có mã lượt [L2:T145]
    (PROSE), cùng luật trích dẫn; sau kiểm tra, ý "partly" giữ với "(chưa chắc)", ý "no" bị bỏ."""
    if read_mode == "agent":
        from . import chat_agent  # nhập muộn: chat_agent dùng các hàm của module này
        return await chat_agent.answer(client, student_id=student_id, grade=grade, question=question,
                                       lessons=lessons, focus_lesson_id=focus_lesson_id,
                                       corrections=corrections, history=history, model=model)
    titles = skill_titles(grade)
    prof = P.build(student_id, lessons, corrections, titles)
    transcripts = {L["lesson_id"]: L.get("segments") or [] for L in lessons}
    topis = {L["lesson_id"]: L.get("topi") or {} for L in lessons}
    prev = next((h.get("lessons_read") for h in reversed(history or []) if h.get("lessons_read")), None)
    main_skills = {L["lesson_id"]: {n for n, sk in prof["skills"].items() for e in sk["timeline"]
                                    if e["lesson"] == L["lesson_id"] and (e.get("role") or e["errors"] >= 2)}
                   for L in lessons}
    read = resolve_lessons(question, lessons, focus_lesson_id, prev, main_skills)
    dates = {L["lesson_id"]: dm(L.get("date")) for L in lessons}
    usage = {"calls": 0, "prompt_chars": 0}
    steps: list[dict] = []  # thời gian từng lượt gọi mô hình, để biết câu trả lời chậm ở đâu
    t_start = time.monotonic()

    async def call(feature: str, system: str, prompt: str):
        usage["calls"] += 1
        usage["prompt_chars"] += len(system) + len(prompt)
        t0 = time.monotonic()
        res = await generate_json(client, model=model, feature=feature, system=system, prompt=prompt)
        steps.append({"step": feature, "sec": round(time.monotonic() - t0, 1),
                      "tokens_est": (len(system) + len(prompt)) // 4})
        return res if isinstance(res, dict) else {}

    lo = max(1, (grade or 6) - 2)
    smap = "\n".join(f"{n['id']} {n['name_vi']}" for n in skill_map.for_grade(grade) if n["grade"] >= lo)
    base = ((f"BẢN ĐỒ KỸ NĂNG:\n{smap}\n\n" if read else "")  # chỉ cần khi đọc bản ghi: gọi tên kỹ năng chưa ghi
            + f"HỒ SƠ HỌC SINH:\n{json.dumps(compact(prof, read), ensure_ascii=False, separators=(',', ':'))}"
            f"\n\nSỐ ĐẾM TÍNH SẴN:\n{json.dumps(counts(prof), ensure_ascii=False, separators=(',', ':'))}")
    past = history_text(history)
    tail = (f"\n\nCÁC LƯỢT HỎI ĐÁP TRƯỚC (cũ → mới):\n{past}" if past else "") + f"\n\nCÂU HỎI CỦA GIA SƯ: {question}"

    def full_ctx() -> str:
        return base + "".join(f"\n\nBẢN GHI BUỔI {lid} (buổi {dates.get(lid, '')}):\n{transcript_text(lid, transcripts[lid])}"
                              for lid in read)

    async def problems_ctx() -> tuple[str, dict]:
        outl = {lid: outline(topis[lid], transcripts[lid], titles) for lid in read}
        listing = "\n\n".join(f"MỤC LỤC BUỔI {lid} (buổi {dates.get(lid, '')}):\n{json.dumps(outl[lid], ensure_ascii=False)}"
                               for lid in read)
        pick = await call("topi_chat_select", SELECT, f"{listing}{tail}")
        info = {"picked": [], "whole_lesson": bool(pick.get("whole_lesson"))}
        ctx = base + "\n\n" + listing
        for lid in read:
            segs = transcripts[lid]
            if info["whole_lesson"] or not outl[lid]:
                idx = list(range(len(segs)))
            else:
                ids = {str(x.get("id")) for x in pick.get("problems") or [] if str(x.get("lesson")) == lid}
                info["picked"] += sorted(ids)
                idx = problem_turns(outl[lid], ids, len(segs))
            if idx:
                ctx += f"\n\nLỜI NÓI ĐÃ CHỌN BUỔI {lid} (buổi {dates.get(lid, '')}; '…' = phần bỏ qua):\n{turns_text(lid, segs, idx)}"
        return ctx, info

    prose = style == "prose"
    alias = lesson_aliases(lessons)

    async def draft_and_check(ctx: str) -> tuple[list[dict], dict, bool]:
        if prose:
            return await prose_and_check(ctx)
        prompt = ctx + tail
        draft = await call("topi_chat", SYSTEM, prompt)
        sentences = resolve_turns(draft.get("sentences") or [], transcripts)
        await verify_counted(sentences)
        retried = False
        if bad(sentences):
            retried = True
            fb = "\n".join(f"- \"{x['text']}\": {x.get('why', '')}" for x in bad(sentences))
            redo = await call("topi_chat", SYSTEM,
                              f"{prompt}\n\nBẢN NHÁP TRƯỚC có các ý CHƯA được lượt trích chứng minh:\n{fb}\n"
                              "Viết lại toàn bộ câu trả lời: mỗi ý 'pupil'/'tutor' chỉ nói đúng điều các lượt cho thấy và "
                              "chọn đúng lượt; bỏ ý không tìm được lượt chứng minh.")
            sentences2 = resolve_turns(redo.get("sentences") or [], transcripts)
            if sentences2:
                await verify_counted(sentences2)
                sentences, draft = sentences2, redo
        return sentences, draft, retried

    async def prose_and_check(ctx: str) -> tuple[list[dict], dict, bool]:
        from .chat_agent import REWRITE, to_sentences  # nhập muộn: chat_agent dùng module này
        prompt = hide_ids(ctx + tail, alias)
        draft = await call("topi_chat_prose", PROSE, prompt)
        text = str(draft.get("answer") or "").strip()
        sentences = to_sentences(text, alias, transcripts)
        await verify_counted(sentences)
        if not first:  # bản nháp đầu tiên, trước mọi lần viết lại hay đọc cả buổi
            first["pupil_claims"] = sum(1 for x in sentences if x["kind"] in CITED)
            first["supported"] = sum(1 for x in sentences if x["kind"] in CITED and x.get("supported") == "yes")
        retried = False
        if bad(sentences) and time.monotonic() - t_start < REWRITE_AFTER_SEC:
            retried = True
            fb = "\n".join(f"- \"{x['text']}\" ({'không có mã lượt' if x['missing'] else x.get('supported')}): "
                           f"{x.get('why', '')}" for x in bad(sentences))
            redo = await call("topi_chat_prose", PROSE,
                              f"{prompt}\n\nBẢN NHÁP:\n{text}\n\nBƯỚC KIỂM TRA thấy các câu sau CHƯA được lượt trích "
                              f"chứng minh:\n{fb}\n\n{REWRITE}")
            text2 = str(redo.get("answer") or "").strip()
            if text2:
                sentences2 = to_sentences(text2, alias, transcripts)
                await verify_counted(sentences2)
                sentences, draft = sentences2, redo
        return sentences, draft, retried

    first: dict = {}

    async def verify_counted(sentences: list[dict]) -> None:
        block = verify_block(sentences, transcripts)
        t0 = time.monotonic()
        n = await verify(client, model, sentences, transcripts)
        usage["calls"] += n
        if block:
            usage["prompt_chars"] += len(VERIFY) + len(block)
            steps.append({"step": "topi_chat_verify", "sec": round(time.monotonic() - t0, 1),
                          "tokens_est": (len(VERIFY) + len(block)) // 4})

    skipped_for_time = False
    mode, fell_back, pick_info = ("full" if read_mode == "full" or not read else "problems"), False, None
    if mode == "problems":
        ctx, pick_info = await problems_ctx()
        sentences, draft, retried = await draft_and_check(ctx)
        # chọn bài chưa đủ: đọc cả buổi. Văn xuôi giữ ý "partly" với "(chưa chắc)", nên chỉ lùi khi có ý sai
        # hay thiếu lượt; không lùi khi đã quá FALLBACK_AFTER_SEC.
        need = [x for x in bad(sentences) if not prose or x.get("supported") != "partly"]
        if need and time.monotonic() - t_start >= FALLBACK_AFTER_SEC:
            skipped_for_time = True
        elif need:
            fell_back = True
            sentences, draft, retried = await draft_and_check(full_ctx())
    else:
        sentences, draft, retried = await draft_and_check(full_ctx())
    dates_all = {**dates, **{a: dates.get(lid, "") for a, lid in alias.items()}}
    unsure = []
    for x in sentences:
        x["text"] = humanize(x["text"], titles, dates_all)
        if prose and x["kind"] in CITED and x.get("supported") == "partly":
            x["text"] = x["text"].rstrip(".") + " (chưa chắc)."
            unsure.append(x)
    dropped = [x for x in bad(sentences) if x not in unsure]
    kept = [x for x in sentences if x not in dropped]
    if not kept:
        kept = [{"text": "Topi chưa tìm được lượt nói nào trong bản ghi chứng minh rõ điều này.", "kind": "note",
                 "turns": [], "missing": False}]
    citations, seen = [], set()
    for i, x in enumerate(kept):
        for t in x["turns"]:
            key = (t["lesson"], t["turn"])
            if key not in seen:
                seen.add(key)
                citations.append({**t, "sentence": i})
    pupil = [x for x in sentences if x["kind"] in CITED]
    total = round(time.monotonic() - t_start, 1)
    log.info("topi chat %.1fs mode=%s fell_back=%s read=%d steps=%s", total, mode, fell_back, len(read),
             " ".join(f"{x['step']}:{x['sec']}s/{x['tokens_est'] // 1000}k" for x in steps))
    return {
        "answer": join_answer(sentences, kept) if prose else " ".join(x["text"] for x in kept),
        "sentences": kept,
        "citations": citations,
        "skills": draft.get("skills") or [],
        "unsure": draft.get("unsure", "") or "",
        "lessons_read": read,
        "reading": {"mode": mode, "style": "prose" if prose else "typed", "fell_back": fell_back,
                    "fallback_skipped_for_time": skipped_for_time, "picked": (pick_info or {}).get("picked", []),
                    "whole_lesson": (pick_info or {}).get("whole_lesson", False),
                    "calls": usage["calls"], "prompt_tokens_est": usage["prompt_chars"] // 4,
                    "seconds": total, "steps": steps},
        "citation_check": {"pupil_claims": len(pupil), "supported": sum(1 for x in pupil if x.get("supported") == "yes"),
                           "dropped": len(dropped), "dropped_items": [{"text": x["text"], "why": x.get("why")} for x in dropped],
                           "retried": retried, "uncertain": sum(1 for c in citations if c.get("uncertain")),
                           "unsure_kept": len(unsure), **({"first_pass": first} if first else {})},
        "model": model,
    }
