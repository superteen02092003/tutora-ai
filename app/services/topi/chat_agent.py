"""Topi chat, chế độ agent (read_mode="agent"): mô hình tự chọn đọc gì bằng công cụ, rồi viết văn xuôi tự do.

Khác chế độ "problems" (đường ống cố định: code chọn buổi → chọn bài → viết theo khuôn câu có loại):
- mô hình được 6 công cụ (danh sách buổi, hồ sơ, tìm lời nói, đọc lượt, mục lục bài, lỗi theo kỹ năng) và tối đa
  MAX_STEPS bước; mỗi bước gọi được tối đa MAX_ACTIONS công cụ cùng lúc;
- câu trả lời là văn xuôi, ngắn theo câu hỏi; luật cứng duy nhất: điều học sinh hay gia sư đã nói/làm phải gắn
  mã lượt [L2:T145]; nhận định và gợi ý của Topi không cần;
- code tách câu, gắn lượt, rồi dùng lại bước VERIFY của chat.py; câu chưa được chứng minh thì mô hình viết lại
  cả câu trả lời một lần (REWRITE, như chế độ problems) và kiểm lại; sau đó "partly" giữ với "(chưa chắc)", "no" bị bỏ.

Vòng lặp dùng JSON "actions / answer" qua generate_json (không dùng tool calling của API): llm.py chưa có
tool calling, và cách này chạy được cả OpenAI lẫn Gemini, đo token như mọi lời gọi khác.
Dạng response giống chế độ problems (answer, sentences, citations, lessons_read, reading, citation_check).
"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata

from . import chat as C
from . import profile as P

log = logging.getLogger("uvicorn.error")

MAX_STEPS = 6
MAX_ACTIONS = 4
MAX_READ = 60      # lượt tối đa mỗi lần read_turns
MAX_HITS = 12      # kết quả tối đa mỗi lần search_lesson
SNIP = 160         # độ dài đoạn trích trong kết quả tìm

AGENT = """Bạn là Topi, trợ lý của gia sư toán. Gia sư hỏi về MỘT học sinh (lớp {grade}) qua nhiều buổi học. Bạn tự tìm và đọc nguồn bằng công cụ, rồi trả lời.

CÔNG CỤ (args dạng JSON):
- list_lessons {{}}: các buổi (mã L1, L2… theo thời gian, ngày, chủ đề, kỹ năng chính).
- get_profile {{}}: hồ sơ do code tính: mỗi kỹ năng có trạng thái và số đếm từng buổi (solo_right_all = lượt tự làm đúng; solo_right_3plus_words = phần có lời đáp từ 3 từ; errors = lượt sai; unfinished = lượt chưa trọn), và tổng tính sẵn. Số đếm là số LƯỢT, không phải số bài. Dùng đúng số này, không tự cộng.
- lesson_outline {{"lesson": "L2"}}: mục lục bài toán Topi đã tách (chủ đề, kỹ năng, khoảng lượt, số lượt em sai).
- search_lesson {{"lesson": "L2", "query": "từ khóa"}}: tìm lượt nói chứa các từ (không dấu cũng được); trả mã lượt và đoạn ngắn.
- read_turns {{"lesson": "L2", "from": 140, "to": 170}}: đọc nguyên lời các lượt (tối đa {max_read} lượt một lần).
- skill_errors {{"skill": "H8.03"}}: các lượt em sai ở một kỹ năng, mọi buổi (mã lượt, Topi ghi sai gì).

CÁCH LÀM:
- Mỗi bước trả về JSON {{"actions": [{{"tool": "...", "args": {{...}}}}]}} (tối đa {max_actions} công cụ một bước, chạy cùng lúc), HOẶC khi đủ nguồn: {{"answer": "câu trả lời", "skills": ["mã kỹ năng nói tới"]}}.
- Có tối đa {max_steps} bước. Đọc vừa đủ: câu hỏi đếm số thường chỉ cần get_profile; câu về một chỗ cụ thể thì tìm hoặc xem mục lục rồi đọc đúng đoạn. Ở bước cuối phải trả lời.
- Bản ghi do máy chép: có thể nghe nhầm, nhất là lời 1–2 từ. GS = gia sư, HS = học sinh. Câu gia sư hỏi đứng TRƯỚC lời em đáp.

CÂU TRẢ LỜI:
- Lời tự nhiên như đồng nghiệp nhắn tin, dài vừa với câu hỏi.
- Trình bày dễ đọc trên điện thoại, xuống dòng bằng \\n. Câu hỏi hẹp (một chỗ, một con số): 1–3 câu liền, không gạch đầu dòng. Câu hỏi rộng (cả buổi, nhiều vấn đề, tiến bộ): câu đầu trả lời thẳng; rồi mỗi ý một dòng bắt đầu bằng "• ", mỗi ý 1–2 câu ngắn; có thể nhóm ý dưới một dòng ngắn kết thúc bằng dấu hai chấm (ví dụ "Em còn vướng:"); để một dòng trống giữa các nhóm; cuối cùng một dòng gợi ý cho buổi sau nếu hợp. Không dùng markdown (**, #), không bảng. Tối đa khoảng 150 từ; chỉ những điều quan trọng nhất, không đọc lại cả hồ sơ.
- LUẬT CỨNG: mỗi câu nói học sinh hoặc gia sư ĐÃ nói/làm/sai gì ở một chỗ cụ thể phải kèm mã lượt chứng minh, đặt trước dấu chấm, ví dụ: "Em nêu sai tỉ số [L2:T145]." (tối đa 3 mã một câu, chỉ mã bạn đã đọc). Chỉ nói đúng điều các lượt đó cho thấy. Lời em 1–2 từ: nói "bản ghi máy ghi … (có thể nghe nhầm)".
- Nhận định, giải thích, gợi ý của bạn và số đếm/trạng thái từ hồ sơ: không cần mã lượt.
- Không có trong nguồn: nói thẳng hồ sơ và bản ghi không cho thấy. Không đoán. Sửa tiền đề sai của câu hỏi nếu có.
- Không viết mã kỹ năng (H8.03…) hay mã buổi (L2) trong câu: gọi kỹ năng bằng tên ngắn, gọi buổi bằng ngày ("buổi 8/12").
- Tiếng Việt, gọi học sinh là "em". Không nêu tên người. Câu trả lời chỉ cho gia sư.
- Người đọc chính là gia sư đã dạy buổi đó: luôn gọi là "bạn" ("bạn đã nhắc…", "khi bạn hỏi…"), KHÔNG viết "gia sư" khi nói việc gia sư đã làm.
- Gia sư muốn nghe audio một đoạn: nói bấm vào mốc giờ ở phần nguồn bên dưới, và trích lại đúng lượt đó."""

REWRITE = """Viết lại TOÀN BỘ câu trả lời, vẫn là văn xuôi tự nhiên, liền mạch, trả lời thẳng câu hỏi; không gọi thêm công cụ.
- Câu về điều em hoặc gia sư đã nói/làm: chỉ nói đúng điều các lượt cho thấy, chọn đúng lượt (đã đọc ở trên) và giữ mã [L2:T145].
- Lời em 1–2 từ: không khẳng định chắc, viết "bản ghi máy ghi … (có thể nghe nhầm)". Gọi gia sư là "bạn", không viết "gia sư". Không đảo thứ tự hỏi–đáp, không gán lời gia sư cho em.
- Dẫn lời ai đó (trong ngoặc kép) thì phải có mã lượt.
- Câu không tìm được lượt chứng minh: bỏ hẳn, hoặc nói như nhận định chung không dẫn lời; nối các câu còn lại cho trơn.
Trả về JSON {"answer": "…", "skills": ["mã"]}."""

# Mã lượt: [L2:T145], cũng nhận [L2:T145,T150], [L2:T145-T147], [L2:T145; L3:T9] (mô hình viết cả các dạng này).
_ONE = r"\[\s*L\d+\s*:\s*T?\s*\d+(?:\s*(?:[,;–-]|và)\s*(?:L\d+\s*:\s*)?T?\s*\d+)*\s*\]"
MARK = re.compile(_ONE)
MARKS = re.compile(_ONE + r"(?:\s*[,;]?\s*" + _ONE + r")*")


def parse_mark(m: str) -> list[tuple[str, int]]:
    """'[L3:T75,T77]' → [('L3', 75), ('L3', 77)]; khoảng 'T75-T77' → 75, 76, 77 (tối đa 3 lượt)."""
    out: list[tuple[str, int]] = []
    lesson = None
    for part in re.split(r"\s*(?:[,;]|và)\s*", m.strip("[] ")):
        x = re.match(r"(?:(L\d+)\s*:\s*)?T?\s*(\d+)(?:\s*[–-]\s*T?\s*(\d+))?$", part.strip())
        if not x:
            continue
        lesson = x.group(1) or lesson
        a = int(x.group(2))
        b = int(x.group(3)) if x.group(3) else a
        out += [(lesson, n) for n in range(a, min(b, a + 2) + 1)] if lesson else []
    return out[:3]


def fold(s: str) -> str:
    """Thường hóa để tìm: bỏ dấu, đ→d, chỉ giữ chữ số và chữ."""
    s = unicodedata.normalize("NFD", (s or "").lower().replace("đ", "d"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^\w]+", " ", s).strip()


def search(segs: list[dict], query: str, limit: int = MAX_HITS) -> list[dict]:
    """Lượt có nhiều từ của câu tìm nhất; cụm liền nhau được cộng thêm. Trả theo thứ tự thời gian."""
    q = fold(query).split()
    if not q:
        return []
    phrase = " ".join(q)
    scored = []
    for i, s in enumerate(segs):
        t = fold(s.get("text", ""))
        toks = set(t.split())
        hit = sum(1 for w in set(q) if w in toks)
        if not hit:
            continue
        score = hit + (len(q) if len(q) > 1 and phrase in t else 0)
        scored.append((score, i))
    best = sorted(sorted(scored, key=lambda x: (-x[0], x[1]))[:limit], key=lambda x: x[1])
    return [{"turn": i, "t": P.clock(segs[i].get("start", 0)), "who": "GS" if segs[i].get("speaker") == "tutor" else "HS",
             "text": segs[i].get("text", "")[:SNIP]} for _, i in best]


def clean_markdown(text: str) -> str:
    """App hiện chữ thường, không đọc markdown: bỏ **, __, #; '- ' / '* ' đầu dòng thành '• '."""
    text = re.sub(r"\*\*|__", "", text or "")
    text = re.sub(r"(?m)^[ \t]*#+[ \t]*", "", text)
    return re.sub(r"(?m)^[ \t]*[-*][ \t]+", "• ", text)


def split_with_breaks(text: str) -> list[tuple[str, str]]:
    """Tách thành câu, giữ chỗ ngắt sau mỗi câu (" ", "\\n" hoặc "\\n\\n") để nối lại đúng bố cục;
    mã lượt đứng sau dấu chấm được gắn về câu trước."""
    pieces = re.split(r"((?<=[.!?…])[ \t]+|[ \t]*\n[ \t\n]*)", clean_markdown(text).strip())
    out: list[list[str]] = []
    for i in range(0, len(pieces), 2):
        p = pieces[i]
        raw = pieces[i + 1] if i + 1 < len(pieces) else ""
        sep = "\n\n" if raw.count("\n") >= 2 else "\n" if "\n" in raw else " "
        lead = re.match(r"^\s*(" + MARKS.pattern + r")\s*[.!?]?\s*", p)
        if lead and out:
            out[-1][0] = out[-1][0].rstrip() + " " + lead.group(1)
            p = p[lead.end():]
        if p.strip():
            out.append([p.strip(), sep])
        elif out and len(sep) > len(out[-1][1]):
            out[-1][1] = sep
    return [(a, b) for a, b in out]


def split_sentences(text: str) -> list[str]:
    return [t for t, _ in split_with_breaks(text)]


def to_sentences(answer: str, alias: dict[str, str], transcripts: dict[str, list[dict]]) -> list[dict]:
    """Câu có mã lượt → ý "pupil" (hoặc "tutor" khi mọi lượt trích là lời gia sư); câu không có → "note".
    resolve_turns của chat.py gắn nguyên văn, bỏ mã sai, và bắt câu dẫn lời mà không trích."""
    raw, seps = [], []
    for s, sep in split_with_breaks(answer):
        seps.append(sep)
        turns = [{"lesson": alias.get(a, a), "turn": n} for m in MARK.findall(s) for a, n in parse_mark(m)][:3]
        text = MARKS.sub("", s)
        text = re.sub(r"\s+([.,;!?])", r"\1", text).strip()
        kind = "note"
        if turns:
            segs = [(transcripts.get(t["lesson"]) or [], t["turn"]) for t in turns]
            speakers = {s_[n].get("speaker") if 0 <= n < len(s_) else None for s_, n in segs}
            kind = "tutor" if speakers == {"tutor"} else "pupil"
        raw.append({"text": text, "kind": kind, "turns": turns})
    out = C.resolve_turns(raw, transcripts)  # giữ thứ tự và số câu (mọi câu đều có chữ)
    for x, sep in zip(out, seps):
        x["sep"] = sep
    return out


class Tools:
    """Công cụ của agent trên dữ liệu đã nạp sẵn (không gọi mạng). Mã buổi thật được đổi thành L1, L2…"""

    def __init__(self, lessons: list[dict], prof: dict, titles: dict[str, str]):
        order = sorted(lessons, key=lambda L: L.get("date") or "")
        self.alias = {f"L{k + 1}": L["lesson_id"] for k, L in enumerate(order)}
        self.back = {v: k for k, v in self.alias.items()}
        self.dates = {L["lesson_id"]: C.dm(L.get("date")) for L in order}
        self.segs = {L["lesson_id"]: L.get("segments") or [] for L in order}
        self.topi = {L["lesson_id"]: L.get("topi") or {} for L in order}
        self.prof, self.titles = prof, titles
        self.touched: list[str] = []  # buổi đã đọc lời nói (lessons_read)

    def _lesson(self, args: dict) -> str:
        a = str((args or {}).get("lesson", "")).strip()
        lid = self.alias.get(a.upper()) or (a if a in self.segs else None)
        if not lid:
            raise ValueError(f"không có buổi {a!r}; dùng {', '.join(self.alias)}")
        return lid

    def _hide(self, obj) -> str:
        """JSON gọn, mã buổi thật → L1, L2…"""
        s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        for lid, a in sorted(self.back.items(), key=lambda x: -len(x[0])):
            s = s.replace(lid, a)
        return s

    def _touch(self, lid: str) -> None:
        if lid not in self.touched:
            self.touched.append(lid)

    def list_lessons(self, args: dict) -> str:
        rows = []
        for a, lid in self.alias.items():
            outl = C.outline(self.topi[lid], self.segs[lid], self.titles)
            topics = list(dict.fromkeys(o["topic"] for o in outl if o.get("topic")))[:4]
            main = [n for n, sk in self.prof["skills"].items() for e in sk["timeline"]
                    if e["lesson"] == lid and (e.get("role") or e["errors"] >= 2)]
            rows.append({"lesson": a, "date": self.dates[lid], "turns": len(self.segs[lid]), "problems": len(outl),
                         "topics": topics, "main_skills": [f"{n} {C.short_name(self.titles.get(n))}" for n in main]})
        return self._hide(rows)

    def get_profile(self, args: dict) -> str:
        return self._hide({"profile": C.compact(self.prof), "totals": C.counts(self.prof)})

    def lesson_outline(self, args: dict) -> str:
        lid = self._lesson(args)
        return self._hide({"lesson": lid, "date": self.dates[lid],
                           "problems": C.outline(self.topi[lid], self.segs[lid], self.titles)})

    def search_lesson(self, args: dict) -> str:
        lid = self._lesson(args)
        self._touch(lid)
        return self._hide({"lesson": lid, "hits": search(self.segs[lid], str(args.get("query", "")))})

    def read_turns(self, args: dict) -> str:
        lid = self._lesson(args)
        segs = self.segs[lid]
        a = max(0, int(args.get("from", 0)))
        b = min(len(segs) - 1, int(args.get("to", a + 30)), a + MAX_READ - 1)
        self._touch(lid)
        if a > b:
            return f"buổi {self.back[lid]} có {len(segs)} lượt (0–{len(segs) - 1})"
        text = "\n".join(f"[T{i} {P.clock(segs[i].get('start', 0))}] {'GS' if segs[i].get('speaker') == 'tutor' else 'HS'}: "
                         f"{segs[i].get('text', '')}" for i in range(a, b + 1))
        return f"Buổi {self.back[lid]} ({self.dates[lid]}), lượt {a}–{b} trên {len(segs)}:\n{text}"

    def skill_errors(self, args: dict) -> str:
        want = str((args or {}).get("skill", "")).strip()
        code = want if want in self.titles or want in self.prof["skills"] else next(
            (n for n, t in self.titles.items() if want and fold(want) in fold(t)), want)
        rows = []
        for a, lid in self.alias.items():
            for pid, ch in sorted((self.topi[lid].get("chains") or {}).items()):
                for s in ch.get("chain", []):
                    if (s.get("actor") == "pupil" and s.get("correct") is False and s.get("skill_node") == code
                            and isinstance(s.get("seg"), int)):
                        rows.append({"lesson": a, "date": self.dates[lid], "turn": s["seg"],
                                     "what_wrong": s.get("what_wrong") or ""})
        rows = sorted({(r["lesson"], r["turn"]): r for r in rows}.values(), key=lambda r: (r["lesson"], r["turn"]))
        return self._hide({"skill": code, "name": C.short_name(self.titles.get(code)), "errors": rows[:20],
                           "total": len(rows)})

    def run(self, tool: str, args: dict) -> str:
        fn = {"list_lessons": self.list_lessons, "get_profile": self.get_profile, "lesson_outline": self.lesson_outline,
              "search_lesson": self.search_lesson, "read_turns": self.read_turns,
              "skill_errors": self.skill_errors}.get(tool)
        if not fn:
            return f"lỗi: không có công cụ {tool!r}"
        try:
            return fn(args if isinstance(args, dict) else {})
        except (ValueError, TypeError) as e:
            return f"lỗi: {e}"


def hints(tools: Tools, read: list[str], focus: str | None, history: list[dict] | None, question: str) -> str:
    rows = [f"Các buổi: " + "; ".join(f"{a} = {tools.dates[lid]}" for a, lid in tools.alias.items())]
    if focus in tools.back:
        rows.append(f"Gia sư đang mở chat từ buổi {tools.back[focus]} ({tools.dates[focus]}).")
    if read:
        rows.append("Câu hỏi có vẻ nói tới: " + ", ".join(f"{tools.back[l]} ({tools.dates[l]})" for l in read) + ".")
    past = C.history_text(history)
    if past:
        rows.append(f"CÁC LƯỢT HỎI ĐÁP TRƯỚC (cũ → mới):\n{past}")
    rows.append(f"CÂU HỎI CỦA GIA SƯ: {question}")
    return "\n".join(rows)


async def answer(client, *, student_id: str, grade: int | None, question: str, lessons: list[dict],
                 focus_lesson_id: str | None = None, corrections: list[dict] | None = None,
                 history: list[dict] | None = None, model: str = "gpt-6-luna") -> dict:
    titles = C.skill_titles(grade)
    prof = P.build(student_id, lessons, corrections, titles)
    tools = Tools(lessons, prof, titles)
    transcripts = tools.segs
    prev = next((h.get("lessons_read") for h in reversed(history or []) if h.get("lessons_read")), None)
    read = C.resolve_lessons(question, lessons, focus_lesson_id, prev)
    system = AGENT.format(grade=grade or "?", max_read=MAX_READ, max_actions=MAX_ACTIONS, max_steps=MAX_STEPS)
    head = hints(tools, read, focus_lesson_id, history, question)
    usage = {"calls": 0, "prompt_chars": 0}
    steps: list[dict] = []
    log_rows: list[str] = []
    actions_done: list[dict] = []
    t_start = time.monotonic()

    async def call(feature: str, sys_: str, prompt: str) -> dict:
        usage["calls"] += 1
        usage["prompt_chars"] += len(sys_) + len(prompt)
        t0 = time.monotonic()
        res = await C.generate_json(client, model=model, feature=feature, system=sys_, prompt=prompt)  # một chỗ để thay khi test
        steps.append({"step": feature, "sec": round(time.monotonic() - t0, 1), "tokens_est": (len(sys_) + len(prompt)) // 4})
        return res if isinstance(res, dict) else {}

    final: dict = {}
    for k in range(1, MAX_STEPS + 1):
        last = k == MAX_STEPS
        prompt = (head + ("\n\nCÁC BƯỚC ĐÃ LÀM:\n" + "\n\n".join(log_rows) if log_rows else "")
                  + f"\n\nBước {k}/{MAX_STEPS}." + (" Đây là bước cuối: trả về {\"answer\": …} ngay." if last else ""))
        res = await call("topi_chat_agent", system, prompt)
        acts = res.get("actions") if isinstance(res.get("actions"), list) else []
        if res.get("answer") or last or not acts:
            final = res
            break
        for a in acts[:MAX_ACTIONS]:
            if not isinstance(a, dict):
                continue
            tool, args = str(a.get("tool", "")), a.get("args") or {}
            out = tools.run(tool, args)
            actions_done.append({"step": k, "tool": tool, "args": args})
            log_rows.append(f">> {tool} {json.dumps(args, ensure_ascii=False)}\n{out}")
    text = str(final.get("answer") or "").strip()
    if not text:  # mô hình hết bước mà chưa trả lời: một lần gọi chỉ để trả lời
        res = await call("topi_chat_agent", system, head + "\n\nCÁC BƯỚC ĐÃ LÀM:\n" + "\n\n".join(log_rows)
                         + "\n\nHết bước: trả về {\"answer\": …} ngay, chỉ từ các nguồn đã đọc.")
        final, text = res, str(res.get("answer") or "").strip()

    async def check(answer_text: str) -> list[dict]:
        out = to_sentences(answer_text, tools.alias, transcripts)
        block = C.verify_block(out, transcripts)
        t0 = time.monotonic()
        usage["calls"] += await C.verify(client, model, out, transcripts)
        if block:
            usage["prompt_chars"] += len(C.VERIFY) + len(block)
            steps.append({"step": "topi_chat_verify", "sec": round(time.monotonic() - t0, 1),
                          "tokens_est": (len(C.VERIFY) + len(block)) // 4})
        return out

    sentences = await check(text)
    first = {"pupil_claims": sum(1 for x in sentences if x["kind"] in C.CITED),
             "supported": sum(1 for x in sentences if x["kind"] in C.CITED and x.get("supported") == "yes")}
    retried = False
    if C.bad(sentences):  # viết lại một lần, như chế độ problems: bỏ ý không chứng minh được mà câu văn vẫn liền
        retried = True
        fb = "\n".join(f"- \"{x['text']}\" ({'không có mã lượt' if x['missing'] else x.get('supported')}): "
                       f"{x.get('why', '')}" for x in C.bad(sentences))
        res = await call("topi_chat_agent", system,
                         head + "\n\nCÁC BƯỚC ĐÃ LÀM:\n" + "\n\n".join(log_rows)
                         + f"\n\nBẢN NHÁP:\n{text}\n\nBƯỚC KIỂM TRA thấy các câu sau CHƯA được lượt trích chứng minh:\n{fb}\n\n"
                         + REWRITE)
        text2 = str(res.get("answer") or "").strip()
        if text2:
            sentences2 = await check(text2)
            if sentences2:
                sentences, text = sentences2, text2
                final = {**final, **{k: v for k, v in res.items() if k == "skills"}}

    dates_alias = {**tools.dates, **{a: tools.dates[lid] for a, lid in tools.alias.items()}}
    kept, dropped, unsure = [], [], []
    for x in sentences:
        x["text"] = C.humanize(x["text"], titles, dates_alias)
        if x["kind"] in C.CITED and x.get("supported") == "no":
            dropped.append(x)
            continue
        if x["kind"] in C.CITED and x.get("supported") == "partly":
            x["text"] = x["text"].rstrip(".") + " (chưa chắc)."
            unsure.append(x)
        kept.append(x)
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
    pupil = [x for x in sentences if x["kind"] in C.CITED]
    total = round(time.monotonic() - t_start, 1)
    log.info("topi chat agent %.1fs steps=%d tools=%s", total, len(steps),
             " ".join(a["tool"] for a in actions_done))
    return {
        "answer": C.join_answer(sentences, kept),
        "sentences": kept,
        "citations": citations,
        "skills": final.get("skills") if isinstance(final.get("skills"), list) else [],
        "unsure": "",
        "lessons_read": tools.touched,
        "reading": {"mode": "agent", "fell_back": False, "picked": [], "whole_lesson": False,
                    "calls": usage["calls"], "prompt_tokens_est": usage["prompt_chars"] // 4,
                    "seconds": total, "steps": steps,
                    "tools": [{"step": a["step"], "tool": a["tool"], "args": a["args"]} for a in actions_done]},
        "citation_check": {"pupil_claims": len(pupil), "supported": sum(1 for x in pupil if x.get("supported") == "yes"),
                           "dropped": len(dropped), "dropped_items": [{"text": x["text"], "why": x.get("why")} for x in dropped],
                           "unsure_kept": len(unsure), "retried": retried, "first_pass": first,
                           "uncertain": sum(1 for c in citations if c.get("uncertain"))},
        "model": model,
    }
