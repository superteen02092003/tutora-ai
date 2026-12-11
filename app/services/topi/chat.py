"""Topi chat: trả lời câu hỏi của gia sư về MỘT học sinh qua nhiều buổi.

Nguồn: hồ sơ học sinh (profile.build), bản đồ kỹ năng của lớp, và — khi câu hỏi về một buổi —
bản ghi của buổi đó. Không bao giờ nạp mọi bản ghi.

Code làm phần mô hình hay sai (chấm 2026-12-11, toptutor-main 10-session-analysis):
- số đếm tính sẵn: theo buổi (gộp mọi kỹ năng) và theo kỹ năng (từng buổi, tổng);
- mỗi trích dẫn được kiểm tra trong bản ghi; giờ sai thì sửa, không thấy thì bỏ;
- câu gia sư hỏi ngay trước lời trích do code lấy từ bản ghi, theo đúng thứ tự, không lấy của mô hình;
- lời học sinh dưới 3 từ đánh dấu "uncertain" (bản ghi máy hay nghe nhầm lời ngắn).
Câu trả lời chỉ cho gia sư, không gửi phụ huynh.
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import profile as P
from . import skill_map
from .llm import generate_json

STATUS_VI = {"improving": "đang tiến bộ", "not_yet": "chưa tiến bộ", "once": "lỗi ở 1 buổi",
             "no_errors": "chưa thấy lỗi", "unclear": "chưa đủ bằng chứng"}

SYSTEM = """Bạn là Topi, trợ lý của gia sư toán. Trả lời câu hỏi của gia sư về MỘT học sinh qua nhiều buổi, CHỈ dựa trên các nguồn được đưa:
1. HỒ SƠ HỌC SINH: mỗi kỹ năng có trạng thái (do code tính, quy tắc chặt) và dòng thời gian từng buổi: "solo_right_all" = mọi lượt em tự làm đúng không cần gợi ý; "solo_right_3plus_words" = phần trong đó có lời đáp từ 3 từ; "errors" = lượt sai; "unfinished" = lượt chưa trọn; bằng chứng (buổi, mốc giờ, trích).
2. SỐ ĐẾM TÍNH SẴN: tổng theo buổi (mọi kỹ năng) và theo kỹ năng (từng buổi và cộng dồn). Dùng đúng các số này, không tự cộng lại.
3. BẢN ĐỒ KỸ NĂNG của lớp: mã và tên. Hồ sơ chỉ chứa những kỹ năng Topi đã phát hiện.
4. Có thể có BẢN GHI của một buổi (máy chép, có thể nghe nhầm, nhất là lời ngắn; lời học sinh thường thiếu).
Quy tắc:
- ĐỘ DÀI VÀ DẠNG: trả lời như một đồng nghiệp nhắn tin, văn xuôi liền mạch, TỐI ĐA khoảng 90 từ (câu hỏi đếm số: tối đa 120 từ). Không dùng gạch đầu dòng, tiêu đề, bảng, chữ đậm. Mở đầu bằng câu trả lời thẳng vào câu hỏi. Chỉ nêu 1–2 điều quan trọng nhất cho câu hỏi này, không liệt kê mọi kỹ năng, không đọc lại cả hồ sơ, không nêu số của từng buổi trừ khi được hỏi đúng số đó. Có thể kết bằng một câu gợi ý hỏi tiếp ("Bạn muốn xem số từng buổi không?").
- Vẫn phải đúng: hỏi tiến bộ thì nêu xu hướng ngắn (ví dụ "lỗi giảm từ 12 xuống 5 ở hai buổi gần nhất"); hỏi tổng thì nói tổng đó đếm cái gì và mã kỹ năng có gộp nhiều nội dung không; hỏi một buổi thì chỉ nêu kỹ năng quan trọng nhất của buổi đó.
- Dùng đúng trạng thái trong hồ sơ. Không tự nâng trạng thái. Số đếm là số LƯỢT, không phải số bài; nêu cả hai số tự làm đúng khi nói về chúng.
- "lỗi ở 1 buổi" và "chưa đủ bằng chứng": chưa đủ để kết luận, không gọi là lỗ hổng.
- Câu hỏi về MỘT buổi (có BẢN GHI): đọc bản ghi trước, tìm mọi lượt liên quan theo đúng thứ tự thời gian (câu gia sư hỏi → lời em → gia sư phản hồi), chỉ dẫn mốc của buổi đó. Khi bản ghi cho thấy một kỹ năng không có trong hồ sơ, gọi đúng mã theo BẢN ĐỒ KỸ NĂNG và nói Topi chưa ghi kỹ năng này. Đừng nói "không có ghi nhận nào khác" khi chỉ xem hồ sơ.
- Lời học sinh 1–2 từ có thể bị nghe nhầm: không khẳng định chắc em đã nói gì; nói "bản ghi máy ghi … nhưng có thể nghe nhầm".
- "citations" chỉ để chứng minh điều câu trả lời NÓI về một lời cụ thể của em: mỗi trích dẫn phải là đúng lời mà một câu trong câu trả lời nhắc tới hoặc dựa vào (tối đa 3). Câu trả lời chỉ là số đếm hoặc trạng thái từ hồ sơ (ví dụ "41 lượt lỗi", "55 lượt đúng", "chưa tiến bộ") thì "citations" để TRỐNG []: số đếm không có lời trích nào chứng minh. Không thêm trích dẫn cho đủ.
- Không có trong nguồn thì nói "hồ sơ và bản ghi không cho thấy điều này". Không đoán.
- Tiếng Việt, ngắn gọn, xưng "bạn" với gia sư, gọi học sinh là "em". Không nêu tên người.
Trả về JSON: {"answer": "...", "citations": [{"lesson": "mã buổi", "t": "h:mm:ss", "quote": "chỉ lời được trích, nguyên văn"}], "skills": ["mã"], "unsure": "điều không chắc, hoặc \\"\\""}"""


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
        series = []
        for e in sk["timeline"]:
            L = by_lesson.setdefault(e["lesson"], {"date": e["date"], "skills": [], **{k: 0 for k in keys}})
            L["skills"].append(node)
            for k in keys:
                L[k] += e.get(k, 0)
                tot[k] += e.get(k, 0)
            series.append(f"{e['date']}: {e['errors']} lỗi")
        by_skill[node] = {"errors_by_lesson": series, "total": tot, "lessons": len(sk["timeline"])}
    return {"note": "solo_right = mọi lượt tự làm đúng; solo_strong = phần có lời đáp từ 3 từ; đếm lượt, không đếm bài",
            "by_lesson": by_lesson, "by_skill": by_skill}


def compact(profile: dict) -> dict:
    out = {"pupil_id": profile["pupil_id"],
           "lessons": [f"{x['lesson']} ({x['date']})" for x in profile["lessons"]], "skills": []}
    for node, sk in profile["skills"].items():
        out["skills"].append({
            "skill": node, "title": sk.get("title"), "status": STATUS_VI.get(sk["status"], sk["status"]),
            "latest": latest(sk["timeline"]),
            "timeline": [{
                "lesson": e["lesson"], "date": e["date"], "role": e.get("role"),
                "solo_right_all": e.get("solo_right", 0), "solo_right_3plus_words": e.get("solo_strong", 0),
                "errors": e["errors"], "unfinished": e.get("unfinished", 0),
                "evidence": [{"t": m["t"], "tutor_asked": m.get("tutor_before"), "quote": m["quote"],
                              "wrong": m.get("what_wrong")} for m in e["error_moments"]]
                + [{"t": m["t"], "quote": m["quote"], "solo_right": True} for m in e["solo_moments"]],
            } for e in sk["timeline"]],
            "tutor_corrections": sk.get("corrections", []),
        })
    return out


def secs(t: str) -> int | None:
    m = re.fullmatch(r"(\d+):(\d{1,2}):(\d{2})", (t or "").strip())
    return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) if m else None


def split_packed(c: dict) -> dict:
    q = c.get("quote", "")
    m = re.match(r'\s*(?:tutor_asked|gs)\s*:\s*[“"]?(.*?)[”"]?\s*;\s*(?:quote|em(?: trả lời)?)\s*:\s*[“"]?(.*?)[”"]?\s*$',
                 q, re.I | re.S)
    if m:
        return {**c, "quote": m[2]}
    if " — " in q:
        return {**c, "quote": q.rsplit(" — ", 1)[1]}
    return c


def check_citations(cites: list[dict], transcripts: dict[str, list[dict]]) -> tuple[list[dict], dict]:
    """Giữ trích có trong bản ghi; sửa giờ; lấy câu gia sư hỏi trước từ bản ghi; đánh dấu lời ngắn."""
    kept: list[dict] = []
    stats: dict[str, Any] = {"ok": 0, "time_fixed": 0, "dropped": 0, "uncertain": 0, "dropped_items": []}
    for c in cites:
        c = split_packed(c)
        segs = transcripts.get(c.get("lesson", ""))
        q, t = P.norm(c.get("quote", "")), secs(c.get("t", ""))
        if not segs or not q:
            stats["dropped"] += 1
            stats["dropped_items"].append(c)
            continue
        pat = re.compile(rf"(?<!\w){re.escape(q)}(?!\w)")  # nguyên từ: "oa" không khớp "hoa"
        hits = [i for i, s in enumerate(segs) if pat.search(P.norm(s.get("text", "")))]
        if not hits:
            hits = [i for i in range(len(segs) - 1)
                    if pat.search(P.norm(segs[i].get("text", "") + " " + segs[i + 1].get("text", "")))]
        if not hits:
            stats["dropped"] += 1
            stats["dropped_items"].append(c)
            continue
        near = sorted((i for i in hits if t is not None and abs(segs[i]["start"] - t) <= 60),
                      key=lambda j: abs(segs[j]["start"] - t))
        i = near[0] if near else min(hits, key=lambda j: abs(segs[j]["start"] - (t or 0)))
        out = {"lesson": c["lesson"], "t": P.clock(segs[i]["start"]), "quote": c["quote"],
               "speaker": segs[i].get("speaker"), "seconds": int(segs[i]["start"])}
        if not near:
            out["t_was"] = c.get("t")
            stats["time_fixed"] += 1
        else:
            stats["ok"] += 1
        if segs[i].get("speaker") != "tutor":
            out["tutor_asked"] = P.tutor_before(segs, i) or ""
        if P.words(c["quote"]) < P.MIN_SOLO_WORDS:  # lời 1–2 từ: máy hay nghe nhầm, khớp dễ trùng
            out["uncertain"] = True
            stats["uncertain"] += 1
        kept.append(out)
    return kept, stats


def skill_titles(grade: int | None) -> dict[str, str]:
    return {n["id"]: n["name_vi"] for n in skill_map.for_grade(grade)}


async def answer(client, *, student_id: str, grade: int | None, question: str, lessons: list[dict],
                 focus_lesson_id: str | None = None, corrections: list[dict] | None = None,
                 model: str = "gpt-6-luna") -> dict:
    titles = skill_titles(grade)
    prof = P.build(student_id, lessons, corrections, titles)
    transcripts = {L["lesson_id"]: L.get("segments") or [] for L in lessons}
    lo = max(1, (grade or 6) - 2)
    smap = "\n".join(f"{n['id']} {n['name_vi']}" for n in skill_map.for_grade(grade) if n["grade"] >= lo)
    ctx = (f"BẢN ĐỒ KỸ NĂNG:\n{smap}\n\nHỒ SƠ HỌC SINH:\n{json.dumps(compact(prof), ensure_ascii=False)}"
           f"\n\nSỐ ĐẾM TÍNH SẴN:\n{json.dumps(counts(prof), ensure_ascii=False)}")
    if focus_lesson_id and focus_lesson_id in transcripts:
        text = "\n".join(f"[{P.clock(s['start'])}] {'GS' if s.get('speaker') == 'tutor' else 'HS'}: {s.get('text', '')}"
                         for s in transcripts[focus_lesson_id])
        ctx += f"\n\nBẢN GHI BUỔI {focus_lesson_id} (câu hỏi về buổi này: đọc bản ghi trước):\n{text}"
    out = await generate_json(client, model=model, feature="topi_chat", system=SYSTEM,
                              prompt=f"{ctx}\n\nCÂU HỎI CỦA GIA SƯ: {question}")
    out = out if isinstance(out, dict) else {}
    cites, stats = check_citations(out.get("citations") or [], transcripts)
    return {"answer": out.get("answer", ""), "citations": cites, "skills": out.get("skills") or [],
            "unsure": out.get("unsure", ""), "citation_check": stats, "model": model}
