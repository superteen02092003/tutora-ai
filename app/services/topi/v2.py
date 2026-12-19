"""Topi v2 — bốn bước nhỏ chép cách suy luận của Opus trên một buổi (toptutor-main, convergence loop, vòng 1,
2026-12-08): S1 bản đồ buổi học, S2 chuỗi từng bài, S3 tổng hợp điểm hiểu sai, S4 viết. Mỗi bước trả JSON và
code kiểm (câu trích, người nói, phạm vi) trước khi bước sau đọc. Xếp lỗ hổng là code.

Gọi: `await run(client, segments, grade, model=..., llm=generate_json)`; `llm` thay được (ví dụ một model khác
trả lời đúng các prompt này) để so cùng một cấu trúc.
"""
import asyncio
import json
import re
from typing import Any, Awaitable, Callable, Optional

from . import mathcheck, skill_map
from .checker import (asks_at_a_step, check_homework, is_confirmation, not_on_own, praises_a_named_question,
                      praises_a_question, quote_in_segment)
from .evidence import chunks
from .llm import generate_json
from .minutes import tidy
from .report import NO_HW, has_ids, shorten, strip_ids

VERSION = "topi-v2.0-r12e"
STATUSES = {"slip", "reactivation", "learning_new", "candidate_misconception"}
FAR_BELOW = 3
PUPIL_MOVES = {"attempt", "answer", "question", "silent"}
TUTOR_MOVES = {"hint", "correction", "gives_answer", "explains", "confirms", "asks", "sets_task"}
LLM = Callable[..., Awaitable[Any]]


def _t(sec: float) -> str:
    s = int(sec or 0)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _segs(segments: list[dict], a: int, b: int) -> str:
    sp = {"tutor": "GS", "student": "HS"}
    return json.dumps([{"i": i, "t": _t(segments[i].get("start", 0)), "sp": sp.get(segments[i].get("speaker"), "?"),
                        "x": segments[i].get("text", "")} for i in range(a, b)], ensure_ascii=False)


# ---------------------------------------------------------------- S1 lesson map
S1_SYSTEM = """You map one part of a recorded 1:1 maths lesson in Vietnamese (a machine transcript: words may be misheard; text starting [KHÔNG RÕ] was unclear to the machine). Segments are {i, t, sp: GS tutor | HS pupil | ?, x}. You also get the skill map node list.

Output ONE JSON object, no markdown:
{"problems": [{"id": "X1", "start_seg", "end_seg", "phase": "teach|practise|review|homework_check|off_topic", "topic": "short Vietnamese description of the task", "skill_node": "the ONE node id it mainly practises, or \"\"", "learnt": "today|before|unknown", "learnt_seg": i or null, "learnt_quote": "verbatim tutor words that show it is new today or was learnt before (e.g. 'học rồi mấy hôm trước'), or \"\""}],
 "homework_tasks": [{"seg", "quote", "task", "due", "due_seg", "due_quote"}],
 "lesson_end_seg": i or null}

Rules:
1. A problem is one task posed (read out, named "bài 3", "câu b") and everything said on it until the next task: attempts, hints, corrections. Teaching a new rule with a worked example is phase "teach". Talk not about maths is "off_topic".
2. "learnt": "today" only if the tutor introduces the rule as new now; "before" if the tutor says or shows it was learnt earlier (reminding, "nhớ lại", "học rồi"); else "unknown". Quote the tutor's words.
3. homework_tasks: only tasks the tutor sets to do at home, each with the tutor's verbatim words; due only if the tutor states a deadline (then due_seg and due_quote are verbatim). [] if none.
4. Every quote is the shortest verbatim words copied from that segment."""


async def s1(llm: LLM, model: str, segments: list[dict], grade: Optional[int]) -> tuple[dict, list]:
    nodes = skill_map.prompt_list(grade)

    async def one(a: int, b: int) -> dict:
        out = await llm(None, model=model, feature="topi2_map", system=S1_SYSTEM, temperature=0.1,
                        prompt=f"Lớp: {grade}\n\nNút kỹ năng (id — tên — dấu hiệu):\n{nodes}\n\nĐoạn:\n{_segs(segments, a, b)}")
        return out if isinstance(out, dict) else {}
    parts = await asyncio.gather(*(one(a, b) for a, b in chunks(segments)))
    known = skill_map.by_id()
    problems, hw, dropped, end = [], [], [], None
    for n, part in enumerate(parts, 1):
        for p in part.get("problems") or []:
            a, b = p.get("start_seg"), p.get("end_seg")
            if not (isinstance(a, int) and isinstance(b, int) and 0 <= a <= b < len(segments)):
                dropped.append({"step": "S1", "label": p.get("id"), "reason": "bad_seg"})
                continue
            p = dict(p, id=f"P{n}-{p.get('id')}")
            if p.get("skill_node") not in known:
                p["skill_node"] = ""
            ls, lq = p.get("learnt_seg"), p.get("learnt_quote") or ""
            if p.get("learnt") in ("today", "before") and not (isinstance(ls, int) and 0 <= ls < len(segments)
                                                               and quote_in_segment(lq, segments[ls].get("text", ""))):
                dropped.append({"step": "S1", "label": f"{p['id']}.learnt", "reason": "quote_not_in_segment"})
                p["learnt"], p["learnt_seg"], p["learnt_quote"] = "unknown", None, ""
            problems.append(p)
        hw += part.get("homework_tasks") or []
        if isinstance(part.get("lesson_end_seg"), int):
            end = part["lesson_end_seg"]
    tasks, hw_drop = check_homework({"homework_tasks": hw}, segments)
    dropped += [dict(d, step="S1") for d in hw_drop]
    return {"problems": sorted(problems, key=lambda p: p["start_seg"]), "homework_tasks": tasks, "lesson_end_seg": end}, dropped


# ---------------------------------------------------------------- S2 problem chains
S2_SYSTEM = """You follow ONE problem of a recorded 1:1 maths lesson in Vietnamese as a chain of moves (machine transcript: words may be misheard; [KHÔNG RÕ] = unclear). Segments are {i, t, sp: GS tutor | HS pupil | ?, x}.

Output ONE JSON object, no markdown:
{"chain": [{"seg": segment index i, "move": "attempt|answer|question|silent|hint|correction|gives_answer|explains|confirms|asks|sets_task", "correct": true|false|"partial"|null, "what_wrong": "if the pupil is wrong or partial: what exactly is wrong, plain Vietnamese, else \"\"", "skill_node": "node id of the skill THIS move uses or gets wrong, or \"\"", "status": "for a wrong or partial pupil move ONLY, one of: slip | reactivation | learning_new | candidate_misconception", "one_token": true|false, "corrects": "for a tutor correction or gives_answer ONLY: the pupil's error it corrects, plain Vietnamese, else \"\"", "independent": true|false, "help": "for a wrong or partial pupil move, and a tutor move with corrects: none | pointed | hint | answer"}],
 "unclear": [segment indices where the pupil's words are too unclear to judge]}

Cite moves by segment index only (no quotes): the words and the speaker are read from that segment. Pupil moves (attempt, answer, question, silent) must be on HS segments, tutor moves on GS segments.

Rules:
1. Keep the pupil's every attempt or answer on the task, and the tutor's reaction to it. Skip chit-chat.
1b. After a wrong or partial pupil move, log EVERY tutor move until the pupil is right again, each with the label for what it does (r12c, Opus comparison):
   - asks: only says it is wrong or asks to check, with no maths content ("sai rồi", "em xem lại đi", "chắc chưa?").
   - hint: names a rule, a step, a sign or a formula, but leaves the step to the pupil ("nhớ điều kiện mẫu khác 0", "xét dấu chỗ này").
   - explains: explains why or how, at length, without stating the pupil's step.
   - correction: says what the right step is ("phải là ngoặc tròn", "x bằng 2 chứ không phải 14").
   - gives_answer: states the answer of the step or the task.
   - confirms: ONLY a bare "đúng rồi" ("right") with no content; a tutor move with maths content is never "confirms".
2. "correct" is for pupil moves only: judge the maths yourself; a pupil repeating the tutor's words is not an attempt.
2b. Judging a pupil's answer (r12e, Khanh's hand check of 5 grade-8 lessons):
   - Judge it against what the tutor actually asked: an answer that answers the question is right, even if it does not name more than was asked ("là gì của AC?" "trung điểm" is right).
   - The transcript's speaker turns can be cut wrongly: a pupil's last words may open the tutor's next turn ("HS: trung điểm của" then "GS: a c đúng rồi…"). When a tutor turn begins with words that complete the pupil's unfinished answer, treat them as the pupil's.
   - Then read the tutor's reaction in the WHOLE problem, not only the next turn: the tutor may check for a few turns before confirming or correcting. Confirming takes many forms (ừ, đúng, chuẩn, chính xác, được, ok, giỏi, repeating the answer and moving on, writing it down); so does correcting (chưa đúng, không phải, phải là…, xem lại, chắc chưa?, asking the same question again, redoing the step). These are examples, not a list.
   - If the pupil's words are cut and the tutor's reaction does not show right or wrong, set correct null and put the index in "unclear"; never log it as an error.
3. A wrong step the pupil copies from the tutor is not the pupil's error.
4. Never judge a pupil move only from a [KHÔNG RÕ] line: put its index in "unclear" and set correct null.
5. skill_node: the skill the move actually uses (a wrong product is a multiplication skill even inside a geometry task).
6. status, decided BEFORE anything else about a wrong or partial pupil move (the closed list, from research on slips, forgetting and misconceptions):
   - slip: the pupil knows it (fixes it at once alone, or does the same thing right elsewhere in this lesson); a slip of the tongue or a misread number.
   - reactivation: the pupil had forgotten something learnt before, the tutor reminds ONCE, and the pupil then applies it right.
   - learning_new: the skill is being taught as new in this lesson and the pupil is still learning it.
   - candidate_misconception: a wrong idea or procedure that is not one of the above.
7. one_token: true if the error rests on a single word or number that could be misheard or misspoken.
8. corrects: the pupil's words are often missing, unclear or put under the tutor's voice. When the tutor corrects the pupil or gives the answer BECAUSE the pupil got something wrong ("sai rồi", "chưa đúng", "phải là …", "em quên …", "điều kiện chung phải là …", "sao lại …"), keep that tutor move and write in "corrects" what the pupil got wrong, with its skill_node, even when the pupil's own wrong move is not in the transcript. Leave it "" when the tutor only explains, asks, or fixes their own slip.
8b. The ONE exception to rule 8: while correcting, the tutor states a general RULE or FORMULA that is wrong as mathematics (for example "a bình cộng hai ab trừ b bình"), or takes the correction back ("trừ á", "ừ em đúng"). Then the pupil may have been right: leave "corrects" "" on the tutor moves of that exchange, and do not mark the pupil wrong there. Everywhere else rules 1 to 8 hold unchanged: when the tutor's rule is right, or only numbers are misheard, log the pupil's error and its "corrects" as before.
9. independent: default true. false ONLY when the tutor is explaining a method or idea that is NEW in this lesson and the pupil's move is part of that explanation (finishing the tutor's sentence, thinking aloud while the new rule is shown). Answering the tutor's question by applying something learnt before (a formula, a rule from an earlier lesson) is independent true, even when the tutor asks step by step.
11. help (rulebook M1, M2, T3): what it took to get the step right after this error. none = the pupil fixed it alone; pointed = the tutor only said it is wrong or "check again", with no content; hint = the tutor gave a method or content hint (which rule, which step, a sign, a formula); answer = the tutor gave the step or the answer. A tutor correction or gives_answer that names the pupil's error is "answer" or "hint".
10. what_wrong / corrects: copy numbers and expressions exactly as said in the segment (do not replace a spoken number with the right one); a root covers only what is said under it (căn x cộng một = √x + 1)."""


def _check_chain(pid: str, items: list, unclear: list, lo: int, hi: int, segments: list[dict], known: dict,
                 dropped: list) -> list:
    """The code checks on the moves the model wrote for one problem (rounds 2-9): a cited segment inside the
    problem, the right speaker for the move, statuses and skill codes known, unclear and misread lines marked."""
    chain = []
    for k, m in enumerate(items):
        # r2: the model cites a segment; words and speaker come from the transcript, never from the model.
        s, move = m.get("seg"), m.get("move")
        sp = segments[s].get("speaker") if isinstance(s, int) and 0 <= s < len(segments) else None
        actor = "pupil" if move in PUPIL_MOVES else ("tutor" if move in TUTOR_MOVES else None)
        ok = (isinstance(s, int) and lo <= s <= hi and actor is not None
              and sp in (("student", "unknown") if actor == "pupil" else ("tutor", "unknown")))
        if not ok:
            dropped.append({"step": "S2", "label": f"{pid}#{k}", "reason": "speaker_move_or_seg"})
            continue
        m = dict(m, actor=actor, quote=str(segments[s].get("text", ""))[:300])
        if actor == "pupil" and m.get("correct") in (False, "partial") and m.get("status") not in STATUSES:
            m["status"] = "candidate_misconception"
        if m.get("skill_node") not in known:
            m["skill_node"] = ""
        if str(segments[s].get("text", "")).lstrip().upper().startswith("[KHÔNG RÕ]") or s in (unclear):
            m["correct"], m["unclear"] = None, True
        if root_scope_misread(m, segments[s].get("text", "")):
            # r9: the prompt rule did not hold (H9HG round 8, 1:35:21): "căn x cộng một" read as √(x + 1).
            m["correct"], m["unclear"], m["corrects"] = None, True, ""
            dropped.append({"step": "S2", "label": f"{pid}#{k}", "reason": "root_scope_misread"})
        chain.append(m)
    return chain


async def s2(llm: LLM, model: str, segments: list[dict], grade: Optional[int], problems: list[dict],
             concurrency: int = 6) -> tuple[dict, list]:
    nodes = skill_map.prompt_list(grade)
    sem = asyncio.Semaphore(concurrency)
    known = skill_map.by_id()
    dropped: list = []

    async def one(p: dict) -> tuple[str, dict]:
        a, b = p["start_seg"], min(len(segments), p["end_seg"] + 3)
        if b - a > 400:
            b = a + 400
        async with sem:
            out = await llm(None, model=model, feature="topi2_chain", system=S2_SYSTEM, temperature=0.1,
                            # r11b: the fixed skill list first, the per-problem part after it, so OpenAI's prompt cache reuses the
                            # prefix across a lesson's problems (0 cached tokens of ~340k when the topic came first).
                            prompt=f"Nút kỹ năng:\n{nodes}\n\nLớp: {grade}\n\nBài: {p.get('topic')} (giai đoạn {p.get('phase')})\n\nĐoạn:\n{_segs(segments, a, b)}")
        out = out if isinstance(out, dict) else {}
        chain = _check_chain(p["id"], out.get("chain") or [], out.get("unclear") or [], a, b - 1, segments, known, dropped)
        return p["id"], {"chain": chain, "tutor_errors": []}
    results = await asyncio.gather(*(one(p) for p in problems))
    return dict(results), dropped


_ROOT_OVER_SUM = re.compile(r"(√|căn)\s*\(\s*[^()]*[+\-−][^()]*\)", re.IGNORECASE)


def root_scope_misread(m: dict, said: str) -> bool:
    """A move whose error rests on a root over a sum (√(x + 1)) while the words only say "căn x cộng ..." with no
    "căn của" / "căn bậc hai của": spoken Vietnamese puts the root on the next term only, so the error is Topi's
    reading, not the pupil's."""
    text = f"{m.get('what_wrong') or ''} {m.get('corrects') or ''}"
    if not _ROOT_OVER_SUM.search(text):
        return False
    up = str(said).upper()
    return "CĂN" in up and "CỦA" not in up


# ---------------------------------------------------------------- S2b the tutor's maths
S2B_SYSTEM = """You check ONLY the TUTOR's mathematics in one problem of a recorded 1:1 maths lesson in Vietnamese (machine transcript: words may be misheard; numbers may be heard wrong). Segments are {i, t, sp: GS tutor | HS pupil | ?, x}.

Redo every number and rule the tutor states or accepts, step by step, yourself. Usual traps:
- similar triangles (or a triangle cut by a midline): areas are in the SQUARE of the side ratio, not the ratio;
- "two triangles share a height" only when they share a vertex and their bases lie on one line;
- each multiplication and division the tutor says or accepts from the pupil ("đúng rồi", "ok");
- which side a midline equals half of; which segments pair in Thales or the angle-bisector ratio;
- signs, fractions, units;
- percent and fraction direction: "A bằng 80% của B" means A = 0.8 × B, so B = A ÷ 0.8; check the tutor does not reverse it, nor accept a pupil's reversed one;
- judge a rule within the problem being worked on: a rule stated for this problem's own case (for example a numerator that cannot be negative) is not an error because it would fail in general.

Output ONE JSON object, no markdown:
{"tutor_errors": [{"seg": segment index where the error is said or accepted, "what": "the tutor's error, plain Vietnamese", "right": "the correct value or rule", "claimed": "the tutor's wrong equality in SymPy syntax if it is arithmetic (e.g. 60/15 = 5), else \"\"", "correct": "the right equality in SymPy syntax, else \"\"", "sure": true|false, "self_corrected": true|false}]}

Rules: report only errors you have recomputed; self_corrected true if the tutor fixes it within a few lines; if a number may just be misheard, set sure false. [] if the tutor's maths is right."""


def _check_tutor_errors(pid: str, items: list, a: int, b: int, segments: list[dict], dropped: list) -> list:
    """The code checks on the tutor errors the model wrote for one problem: a cited segment inside the range,
    SymPy re-does every arithmetic claim, shown only when sure and not self-corrected (rounds 2-4)."""
    kept = []
    for k, e in enumerate(items):
        s = e.get("seg")
        if not (isinstance(s, int) and a <= s < b) or not e.get("what"):
            dropped.append({"step": "S2b", "label": f"{pid}.tutor_errors[{k}]", "reason": "bad_seg"})
            continue
        claimed, correct = e.get("claimed") or "", e.get("correct") or ""
        # Arithmetic claims are re-done by SymPy: the tutor's equality must be false and the fix true.
        if claimed and (mathcheck.identity_holds(claimed) is not False or (correct and mathcheck.identity_holds(correct) is not True)):
            dropped.append({"step": "S2b", "label": f"{pid}.tutor_errors[{k}]", "reason": "sympy_disagrees"})
            continue
        # r4: shown to the tutor only when sure and not fixed by the tutor within a few turns.
        kept.append(dict(e, quote=str(segments[s].get("text", ""))[:300], verified=bool(claimed),
                         show=bool(e.get("sure")) and not bool(e.get("self_corrected"))))
    return kept


async def s2b(llm: LLM, model: str, segments: list[dict], grade: Optional[int], problems: list[dict],
              chains: dict, concurrency: int = 6) -> list:
    sem = asyncio.Semaphore(concurrency)
    dropped: list = []

    async def one(p: dict) -> None:
        a, b = p["start_seg"], min(len(segments), p["end_seg"] + 3)
        if b - a > 400:
            b = a + 400
        async with sem:
            out = await llm(None, model=model, feature="topi2_tutor_maths", system=S2B_SYSTEM, temperature=0.1,
                            prompt=f"Lớp: {grade}\n\nBài: {p.get('topic')}\n\nĐoạn:\n{_segs(segments, a, b)}")
        out = out if isinstance(out, dict) else {}
        kept = _check_tutor_errors(p["id"], out.get("tutor_errors") or [], a, b, segments, dropped)
        chains.setdefault(p["id"], {"chain": [], "tutor_errors": []})["tutor_errors"] = kept
    await asyncio.gather(*(one(p) for p in problems))
    return dropped


# ---------------------------------------------------------------- status check (r5)
def verify_statuses(problems: list[dict], chains: dict) -> list:
    """r5: the model PROPOSES a status for each wrong or partial pupil move; code keeps it only with evidence in
    the lesson, else the move is a candidate misconception. Round 4 trusted the label and lost real gaps
    (toptutor-main, convergence round 4: Luna labelled 27 of 45 errors learning_new on U4D).
    - learning_new: only inside a teach phase, or before the tutor's first explanation of that skill today.
    - slip: only if the pupil does the same skill right elsewhere in the lesson.
    - reactivation: only if the pupil later does the same skill right, with no wrong move on it after that."""
    pinfo = {p["id"]: p for p in problems}
    order = sorted((m["seg"], pid, k) for pid, c in chains.items() for k, m in enumerate(c.get("chain") or []))
    def skill(pid, m):
        return m.get("skill_node") or pinfo.get(pid, {}).get("skill_node") or ""
    pupil = [(seg, pid, chains[pid]["chain"][k]) for seg, pid, k in order if chains[pid]["chain"][k]["actor"] == "pupil"]
    changed = []
    for seg, pid, m in pupil:
        st = m.get("status")
        if m.get("correct") not in (False, "partial") or st not in ("slip", "reactivation", "learning_new"):
            continue
        sk, p = skill(pid, m), pinfo.get(pid, {})
        same = [(s2, x) for s2, pid2, x in pupil if skill(pid2, x) == sk and sk and not x.get("unclear")]
        ok = False
        if st == "learning_new":
            ls = p.get("learnt_seg")
            ok = p.get("phase") == "teach" or (p.get("learnt") == "today" and isinstance(ls, int) and seg < ls)
        elif st == "slip":
            ok = any(x is not m and x.get("correct") is True for _, x in same)
        elif st == "reactivation":
            later_right = [s2 for s2, x in same if s2 > seg and x.get("correct") is True]
            ok = bool(later_right) and not any(s2 > min(later_right) and x.get("correct") in (False, "partial") for s2, x in same)
        m["status_proposed"] = st
        if not ok:
            m["status"] = "candidate_misconception"
            changed.append({"step": "status", "label": f"{pid}@{seg}", "reason": f"{st}_without_evidence"})
    return changed


# ---------------------------------------------------------------- S3 synthesis
# Decision 2026-12-08 (items 4-5): habits are LH1-LH6 only; attention, memory, mood, ability or any condition
# is never inferred, named or stored. A habit without one of these ids, or naming such a state, is dropped by code.
HABIT_IDS = ("LH1", "LH2", "LH3", "LH4", "LH5", "LH6")
BANNED_HABIT_WORDS = re.compile(
    r"\b(?:mất tập trung|thiếu tập trung|kém tập trung|không tập trung|trí nhớ|hay quên|tâm trạng|tăng động|lo âu|"
    r"trầm cảm|tự kỷ|rối loạn|thông minh|chậm hiểu|lười|dốt|adhd|attention|memory|mood)\b", re.I)
S3_SYSTEM = """You get the moves of every problem of one 1:1 maths lesson (already checked against the transcript; no transcript). Each pupil move has a ref "problem#k". Find what the pupil misunderstands, the way a senior tutor reviewing the lesson would.

Output ONE JSON object, no markdown:
{"misunderstandings": [{"what": "what the pupil does wrong, plain Vietnamese", "procedure": "the wrong procedure or idea that produces these errors, in one line", "skill_node": "node id", "refs": ["problem#k", ...], "progress_later": true|false, "progress_ref": "problem#k or \"\"", "why": "one line: why this is a real gap, or why it is still being learnt or uncertain"}],
 "habits": [{"lh": "LH1".."LH6", "what": "what the pupil did, plain Vietnamese", "refs": [...]}],
 "slips": [{"what", "ref"}]}

Rules:
1. Moves with "independent" false inside new teaching do not count. A misunderstanding is the SAME wrong idea coming back in SEPARATE attempts; cite every move that shows it: the pupil's wrong or partial attempts, silence when asked, and the tutor's corrections whose "corrects" names the pupil's error (the transcript often misses the pupil's own words). Group across problems.
1b. List EVERY distinct misunderstanding you can defend, each skill separately (for example: choosing the theorem, pairing segments, solving the proportion, the angle-bisector ratio, which side a midline halves), including those the pupil gets right later (progress_later true): they are kept to watch, not dropped.
2. Only pupil moves with status candidate_misconception, and tutor corrections with "corrects", can make a misunderstanding. Moves marked slip, reactivation or learning_new go to "slips" or are left out; a reactivation is never a gap.
2b. Name the wrong procedure ("procedure"); a misunderstanding needs a procedure that explains every move you cite.
3. A problem in phase "teach" whose skill is learnt "today" is the pupil meeting it now: only errors in later problems count.
4. progress_later: the pupil later does the same thing right on their own (give its ref).
5. Do not use a tutor's own error as the pupil's; tutor errors are listed apart.
6. Only refs from the input.
7. A habit is one of these six, by its id: LH1 đọc kỹ đề, LH2 nghĩ trước khi trả lời, LH3 tự kiểm tra lại, LH4 trình bày, nói ra cách làm, LH5 không ngại bài khó, LH6 hỏi khi bí. No other habit. Nothing about attention, memory, mood, ability or any condition.
7b. LH6 is exactly "hỏi khi bí": the pupil is stuck, cannot go on, and asks for help with the step. A question that only CONFIRMS what the pupil can already do or has just done ("phải không ạ?", "dấu trừ đúng không ạ?") is NOT LH6, not any other habit, and not a misunderstanding: leave it out."""


def _s3_input(problems: list[dict], chains: dict, compact: bool = False) -> str:
    """compact (r12, lean path): only the moves S3 can cite - pupil moves and tutor corrections - with short quotes."""
    rows = []
    for p in problems:
        c = chains.get(p["id"]) or {}
        rows.append({"problem": p["id"], "topic": p.get("topic"), "phase": p.get("phase"), "skill_node": p.get("skill_node"),
                     "learnt": p.get("learnt"),
                     "moves": [{"ref": f"{p['id']}#{k}", "actor": m["actor"], "move": m["move"], "correct": m.get("correct"),
                                "what_wrong": m.get("what_wrong", ""), "skill_node": m.get("skill_node", ""), "quote": m.get("quote", ""),
                                "status": m.get("status", ""), "corrects": m.get("corrects", ""), "independent": m.get("independent", True)}
                               for k, m in enumerate(c.get("chain") or [])
                               if not compact or m["actor"] == "pupil" or (m.get("corrects") or "").strip()],
                     "tutor_errors": [e.get("what") for e in c.get("tutor_errors") or []]})
        if compact:
            for mv in rows[-1]["moves"]:
                mv["quote"] = mv["quote"][:120]
                for k_ in ("corrects", "what_wrong", "status"):
                    if not mv.get(k_):
                        mv.pop(k_, None)
    return json.dumps(rows, ensure_ascii=False)


async def s3(llm: LLM, model: str, problems: list[dict], chains: dict, compact: bool = False) -> tuple[dict, list]:
    out = await llm(None, model=model, feature="topi2_synth", system=S3_SYSTEM, temperature=0.1,
                    prompt="Các bài và nước đi:\n" + _s3_input(problems, chains, compact))
    out = out if isinstance(out, dict) else {}
    moves = {f"{pid}#{k}": (pid, m) for pid, c in chains.items() for k, m in enumerate(c.get("chain") or [])}
    pinfo = {p["id"]: p for p in problems}
    known = skill_map.by_id()
    dropped, kept = [], []

    def counts(r: str) -> bool:
        """Is move r evidence of a pupil gap? (rules of rounds 4-10; rulebook M2, M5)"""
        pid, m = moves.get(r, (None, None))
        if not m:
            return False
        # r6: a tutor correction that names the pupil's error is evidence of it (round 5, H9M).
        by_tutor = m["actor"] == "tutor" and m.get("move") in ("correction", "gives_answer") and bool((m.get("corrects") or "").strip())
        if not by_tutor and (m["actor"] != "pupil" or m.get("unclear") or m.get("correct") not in (False, "partial") and m.get("move") != "silent"):
            return False
        p = pinfo.get(pid, {})
        # r7/r7b: an error while the skill is first taught is not a gap; the label is trusted only inside new teaching.
        if m.get("independent") is False and (p.get("phase") == "teach" or p.get("learnt") == "today"):
            return False
        if p.get("phase") == "teach" and p.get("learnt") == "today":  # meeting it now: not yet a gap
            return False
        if m.get("status") in ("slip", "reactivation", "learning_new"):  # r4: never a gap
            return False
        # r10, rulebook M2: fixed alone or once pointed at, on a skill done right elsewhere today: a slip.
        if m.get("help") in ("none", "pointed") and _right_elsewhere(pid, m, chains, pinfo):
            return False
        return True

    def skill_of(r: str) -> str:
        pid, m = moves[r]
        return m.get("skill_node") or pinfo.get(pid, {}).get("skill_node") or ""

    def seg_of(r: str) -> int:
        return moves[r][1].get("seg") if isinstance(moves[r][1].get("seg"), int) else 10 ** 9
    evidence = sorted((r for r in moves if counts(r)), key=seg_of)
    for j, mu in enumerate(out.get("misunderstandings") or []):
        refs = [r for r in mu.get("refs") or [] if counts(r)]
        # r11, rulebook M3: code counts the errors. Every error the chains found on the named skill is attached,
        # not only those the model cited (pupil 75362895 lesson 7: 5-7 N10.02 errors found, one cited, so no gap).
        sk = mu.get("skill_node")
        refs += [r for r in evidence if r not in refs and sk and skill_of(r) == sk]
        refs.sort(key=seg_of)
        # r4: a move resting on one word or number counts only with another, not one-token, move beside it.
        if refs and all(moves[r][1].get("one_token") and moves[r][1]["actor"] == "pupil" for r in refs):
            refs = []
        if not refs or mu.get("skill_node") not in known:
            dropped.append({"step": "S3", "label": f"misunderstanding[{j}]", "reason": "no_valid_pupil_ref_or_node"})
            continue
        prog = mu.get("progress_ref") if mu.get("progress_ref") in moves else ""
        kept.append({"what": mu.get("what", ""), "why": mu.get("why", ""), "procedure": mu.get("procedure", ""),
                     "skill_node": mu["skill_node"], "refs": refs,
                     "problems": sorted({moves[r][0] for r in refs}), "progress_later": bool(mu.get("progress_later")) and bool(prog),
                     "progress_ref": prog})
    # r11, rulebook M3/M4: a skill with counted errors in 2+ problems that the model did not name is added by code,
    # described by its first error (lesson 7: the synthesis named nothing in one run of three).
    named = {k["skill_node"] for k in kept}
    by_skill: dict = {}
    for r in evidence:
        sk = skill_of(r)
        if sk and sk in known and sk not in named:
            by_skill.setdefault(sk, []).append(r)
    for sk, refs in by_skill.items():
        if len({moves[r][0] for r in refs}) >= 2 and not all(moves[r][1].get("one_token") for r in refs):
            first = moves[refs[0]][1]
            kept.append({"what": first.get("what_wrong") or first.get("corrects") or "", "why": "counted by code (M3)", "procedure": "",
                         "skill_node": sk, "refs": refs, "problems": sorted({moves[r][0] for r in refs}),
                         "progress_later": False, "progress_ref": "", "source": "code"})
    habits = []
    for h in out.get("habits") or []:
        refs = [r for r in h.get("refs") or [] if r in moves]
        # Decision 2026-12-18: a pupil's question that only confirms ("dấu trừ đúng không ạ?") is no habit, LH6 included.
        asks = [r for r in refs if moves[r][1]["actor"] == "pupil" and is_confirmation(moves[r][1].get("quote"))]
        h = {"lh": h.get("lh"), "what": str(h.get("what") or ""), "refs": [r for r in refs if r not in asks]}
        if asks and not h["refs"]:
            dropped.append({"step": "S3", "label": "habit", "reason": "a_confirmation_is_no_habit"})
        elif h["lh"] in HABIT_IDS and h["refs"] and not BANNED_HABIT_WORDS.search(h["what"]):
            habits.append(h)
        else:
            dropped.append({"step": "S3", "label": "habit", "reason": "not_an_lh_habit_or_names_a_condition"})
    # the same ban on what is stored of the maths: a misunderstanding or slip that names a condition goes
    for m in list(kept):
        if BANNED_HABIT_WORDS.search(" ".join(str(m.get(k) or "") for k in ("what", "why", "procedure"))):
            kept.remove(m)
            dropped.append({"step": "S3", "label": "misunderstanding", "reason": "names_a_condition"})
    slips = [s for s in out.get("slips") or [] if s.get("ref") in moves and not BANNED_HABIT_WORDS.search(str(s.get("what") or ""))]
    return {"misunderstandings": kept, "habits": habits, "slips": slips}, dropped


EPISODE_S = 90
MAX_CHECKS = 2  # r8: at most two "needs checking" items a lesson, or the tutor stops reading them


_FOREIGN = re.compile(r"[\u0370-\u03FF\u0400-\u052F\u0590-\u06FF\u0E00-\u0E7F\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]+")


def clean(text: str) -> str:
    """strip_ids, and drop any run of a non-Latin script (Hebrew, Cyrillic, CJK, Thai...) the model let slip."""
    text = re.sub(r"\x1b\[[^a-zA-Z]*[a-zA-Z]|[\x00-\x08\x0b-\x1f]", "", text or "")  # terminal codes in an answer (2026-12-13)
    return " ".join(_FOREIGN.sub(" ", strip_ids(text)).split())


def _right_elsewhere(pid: str, m: dict, chains: dict, pinfo: dict) -> bool:
    sk = m.get("skill_node") or pinfo.get(pid, {}).get("skill_node")
    return bool(sk) and any(x is not m and x.get("actor") == "pupil" and x.get("correct") is True
                            and (x.get("skill_node") or pinfo.get(p2, {}).get("skill_node")) == sk
                            for p2, c in chains.items() for x in c.get("chain") or [])


_HELP_RANK = {"none": 0, "pointed": 1, "hint": 2, "answer": 3}
# r12d: a follow-up question the tutor sets after the error, before the pupil is right again, leads the pupil at least
# as much as "check again" (Luna labelled 231 tutor moves sets_task against Opus's 125 on lessons 4-8 of pupil 75362895).
_HELP_OF_MOVE = {"asks": "pointed", "sets_task": "pointed", "hint": "hint", "explains": "hint", "correction": "answer", "gives_answer": "answer"}


def derive_help(chains: dict) -> list:
    """r10b: the help an error needed is read from what happens next in its problem, in code: the pupil right again
    before any tutor move = none; else the strongest tutor move before the pupil is right again (asks = pointed,
    hint or explains = hint, correction or gives_answer = answer). Luna's own label matched the hand-checked error
    table in 40% of errors and said "none" for 55 errors the tutor hinted or answered (round 10)."""
    changed = []
    for pid, c in chains.items():
        seen, ch = set(), []
        for m in c.get("chain") or []:  # r12c: the same pupil error logged twice at one segment counts once
            key = (m.get("seg"), m.get("actor")) if m.get("actor") == "pupil" and m.get("correct") in (False, "partial") else None
            if key and key in seen:
                changed.append({"step": "dedup", "label": f"{pid}@{m.get('seg')}", "reason": "same pupil error twice"})
                continue
            seen.add(key)
            ch.append(m)
        c["chain"] = ch
        for k, m in enumerate(ch):
            if m.get("actor") != "pupil" or m.get("correct") not in (False, "partial"):
                continue
            best = None
            for x in ch[k + 1:]:
                if x.get("actor") == "pupil":
                    if x.get("correct") is True:
                        best = best or "none"
                        break
                    continue
                h = _HELP_OF_MOVE.get(x.get("move"))
                if h and (best is None or _HELP_RANK[h] > _HELP_RANK[best]):
                    best = h
            if best is None:
                continue  # nothing after it in the problem: keep the model's label
            if best != m.get("help"):
                changed.append({"step": "help", "label": f"{pid}@{m.get('seg')}", "reason": f"{m.get('help')}->{best}"})
            m["help_model"], m["help"] = m.get("help"), best
    return changed


def apply_rulebook(res: dict, segments: list[dict]) -> dict:
    """r10: the rules of the gap-model rulebook (40-processes/11-gap-model-rules/register.md in toptutor-main) that
    the code decides after the model has observed:
    - M6 improving (first star): after the last error on a gap's skill, a NEW problem on the same skill solved right
      with no help, later in the lesson, the pupil working on their own.
    - T1: at most one tutor maths error shown a lesson: one on the focus skill's problems, else the first sure one;
      the rest kept, not shown.
    - T3: the share of pupil errors where the tutor gave the answer, per lesson."""
    chains = res.get("chains") or {}
    pinfo = {p["id"]: p for p in (res.get("map") or {}).get("problems") or []}
    moves = [(seg_, pid, m) for pid, c in chains.items() for m in c.get("chain") or [] for seg_ in [m.get("seg")] if isinstance(seg_, int)]
    for g in (res.get("plan") or {}).get("gaps") or []:
        sk = g["node"]
        last = max([mm.get("seg") for mm in g.get("moments") or [] if isinstance(mm.get("seg"), int)] or [-1])
        err_pids = {r.split("#")[0] for r in g.get("refs") or []}
        star = next((m for seg_, pid, m in sorted(moves, key=lambda x: x[0]) if seg_ > last and pid not in err_pids
                     and m.get("actor") == "pupil" and m.get("correct") is True and m.get("independent", True) is not False
                     and (m.get("skill_node") or pinfo.get(pid, {}).get("skill_node")) == sk and not m.get("unclear")), None)
        g["level"] = "improving" if star else "open"
        g["rules"] = sorted(set(g.get("rules") or []) | {"M1", "M3" if g.get("role") == "focus" else "M1"} | ({"M6"} if star else set())
                            | ({"M4"} if (g.get("episodes") or 0) >= 2 else set()))
        if star:
            g["star"] = {"seg": star["seg"], "t": _t(segments[star["seg"]].get("start", 0)), "quote": star.get("quote", "")}
    focus = next((g for g in (res.get("plan") or {}).get("gaps") or [] if g.get("role") == "focus"), None)
    focus_pids = {r.split("#")[0] for r in (focus or {}).get("refs") or []}
    errs = [e for e in res.get("tutor_errors") or [] if e.get("show", True) and e.get("sure", True)]
    pick = next((e for e in errs if e.get("problem") in focus_pids), errs[0] if errs else None)
    for e in res.get("tutor_errors") or []:
        e["shown"] = e is pick
    pupil_errs = [m for _, _, m in moves if m.get("actor") == "pupil" and m.get("correct") in (False, "partial") and not m.get("unclear")]
    answered = [m for m in pupil_errs if m.get("help") == "answer"]
    res["tutor_stats"] = {"pupil_errors": len(pupil_errs), "tutor_gave_answer": len(answered),
                          "gave_answer_share": round(len(answered) / len(pupil_errs), 2) if pupil_errs else None, "rule": "T3"}
    return res


def _readable(problem, answer) -> bool:
    """True when SymPy can parse both sides, so a False from mathcheck.verify means a wrong answer, not unreadable."""
    try:
        parts = [x for x in str(problem or "").split("=") if x.strip()] + [x.split("=")[-1] for x in str(answer or "").split(",") if x.strip()]
        return bool(parts) and all(mathcheck._parse(mathcheck._clean(x)) is not None for x in parts)
    except Exception:  # noqa: BLE001
        return False


def rank(synth: dict, chains: dict, segments: list[dict], grade: Optional[int]) -> list[dict]:
    """Code: confidence and focus. high = shown in ≥ 2 problems; medium = one problem, no progress later;
    low = one problem with progress later (watch). A skill FAR_BELOW grades under the pupil's is never the focus."""
    known = skill_map.by_id()
    moves = {f"{pid}#{k}": m for pid, c in chains.items() for k, m in enumerate(c.get("chain") or [])}
    rows = []
    # r5: one skill is one gap. The model may split a skill into several misunderstandings (Luna, U4D round 5:
    # H8.03 three times in one run), which broke the vote and hid two-problem evidence; merge them first.
    merged: dict = {}
    for mu in synth["misunderstandings"]:
        k = mu["skill_node"]
        if k not in merged:
            merged[k] = dict(mu, problems=list(mu["problems"]), refs=list(mu["refs"]))
            continue
        m0 = merged[k]
        m0["problems"] += [p for p in mu["problems"] if p not in m0["problems"]]
        m0["refs"] += [r for r in mu["refs"] if r not in m0["refs"]]
        m0["progress_later"] = bool(m0.get("progress_later")) and bool(mu.get("progress_later"))
    for mu in merged.values():
        mu["refs"].sort(key=lambda r: moves[r]["seg"])
        n = len(mu["problems"])
        # r7: one wrong attempt with its corrections is ONE episode (Khanh, review of round 6: "hai mốc đều thuộc cùng
        # một lần"). Moments in the same problem within EPISODE_S seconds are one episode; a gap needs two episodes.
        # r7c: measured from the START of the episode, not chained move to move: a pupil failing the same step
        # again ten minutes later in one long problem is a new attempt (H9HG, round 7b, N9.15 lost as "one episode").
        eps, start = 0, {}
        for r in mu["refs"]:
            pid = r.split("#")[0]
            t = segments[moves[r]["seg"]].get("start", 0)
            if pid not in start or t - start[pid] > EPISODE_S:
                eps += 1
                start[pid] = t
        mu["episodes"] = eps
        conf = "low" if eps < 2 else ("high" if n >= 2 else ("medium" if not mu["progress_later"] else "low"))
        node = known[mu["skill_node"]]
        far = isinstance(grade, int) and isinstance(node.get("grade"), int) and node["grade"] <= grade - FAR_BELOW
        first = moves[mu["refs"][0]]
        rows.append({"node": mu["skill_node"], "title": node["name_vi"], "mistake": clean(mu["what"]), "confidence": conf,
                     "far_below": far, "problems": n, "refs": mu["refs"],
                     "moments": [{"seg": moves[r]["seg"], "t": _t(segments[moves[r]["seg"]].get("start", 0)), "quote": moves[r].get("quote", ""),
                                  "by": moves[r]["actor"],
                                  "what_wrong": moves[r].get("what_wrong") or moves[r].get("corrects", "")} for r in mu["refs"]],
                     "seg": first["seg"], "quote": first.get("quote", ""), "progress_later": mu["progress_later"], "episodes": mu["episodes"]})
    order = {"high": 0, "medium": 1, "low": 2}
    rows.sort(key=lambda r: (order[r["confidence"]], r["far_below"], -r["problems"], r["node"]))
    focus_taken = False
    for i, r in enumerate(rows):
        r["rank"] = i + 1
        if r["confidence"] == "low":
            # r8: one wrong attempt is a gap to CHECK, not hidden (gap-model.md M1; Codex rubric "cần kiểm tra");
            # got right later alone is "improving", kept to watch.
            needed = any(moves[x].get("actor") == "tutor" or moves[x].get("help") in ("hint", "answer") for x in r["refs"])
            # r10b, rulebook M1: only an error that needed a method hint or the answer opens a skill to check.
            r["role"] = "check" if needed and not r["progress_later"] else "watch"
        elif not focus_taken and not r["far_below"]:
            r["role"], focus_taken = "focus", True
        else:
            r["role"] = "next"
    # r5: one skill is shown once; a watch row for a skill already shown as focus or next is dropped
    # (U29, round 5: H5.02 came back as both focus and watch).
    shown = {r["node"] for r in rows if r["role"] not in ("watch", "check")}
    rows = [r for r in rows if r["role"] not in ("watch", "check") or r["node"] not in shown]
    checks = sorted((r for r in rows if r["role"] == "check"), key=lambda r: -len(r["moments"]))
    for r in checks[MAX_CHECKS:]:
        r["role"] = "watch"
    return rows


# ---------------------------------------------------------------- S4 writers
TEACHING_SKILLS = {"B1": "Để em thử trước", "B2": "Hỏi câu dẫn dắt", "B3": "Để em giải thích",
                   "B4": "Kiểm tra em hiểu chưa", "C1": "Tìm nguyên nhân lỗi trước khi sửa",
                   "C2": "Chỉ ra dòng sai để em tự sửa", "A1": "Mở đầu bằng ôn nhanh",
                   "A2": "Nói rõ mục tiêu buổi học", "A3": "Chia nhỏ bước, làm mẫu một bài",
                   "A4": "Em tự tóm tắt cuối buổi", "D1": "Hiểu bản chất trước công thức",
                   "E1": "Dạy em tự kiểm tra bài"}
S4_SYSTEM = """You write, in Vietnamese, what a tutoring assistant app gives after one 1:1 maths lesson, ONLY from the checked findings you get (no transcript). Address the tutor as "bạn", the pupil as "em" in tutor text and "con" in parent text. No codes, no ids, no markdown, no maths symbols in parent text.

Output ONE JSON object:
{"zalo": {"content": "", "homework": "", "notes": ""},
 "tips": {"did_well": {"skill", "text", "seg"}, "try_next": {"skill", "text", "seg"}, "talk_more": {"skill", "text", "seg"}},
 "check": [{"say": "Hỏi: …", "problem": "SymPy expression or equation", "answer": "SymPy", "skill": ""}]}

Rules:
- zalo fields: 1–2 full sentences, 100–160 characters each. content: what the lesson covered (from the problem topics). homework: see HOMEWORK below. notes: first at most one thing con DID RIGHT ON THEIR OWN today, taken from "done_alone" only (a step or an exercise solved right without help, or, best, an own mistake found and fixed; not a formula they have drilled). Or, when "asked_at_a_step" has one, that con was stuck and asked about the exact step: name the topic of that step in plain words ("Con biết hỏi đúng chỗ chưa hiểu về quy tắc đổi dấu"). No other question is praised: not a vague one, not one that wants the answer, not one that only checks what con can already do ("phải không ạ?"). With "done_alone" and "asked_at_a_step" both empty, praise nothing: never invent it. Then "Con cần luyện thêm phần …" with the NAME of the focus topic as a parent knows it from the school book (for example "hằng đẳng thức", "phân tích đa thức thành nhân tử") and at most one plain reason ("con còn hay nhầm dấu"). A parent cannot follow a worked step: no numbers, letters, formulas or steps of an exercise (wrong: "con đổi x cộng ba thành x cộng một phẩy năm"). With no focus, or a focus that has "skill_unsure": only what was done well, no topic to practise (nobody knows yet which one it is); with "done_alone" and "asked_at_a_step" empty too, notes is "". The reader is the PARENT: the child is "con", the tutor is "gia sư", never "bạn" or "em".
- HOMEWORK (zalo.homework). When "homework" lists tasks the tutor set: only those tasks, with a deadline only if one is given (say nothing about a missing deadline); if no task says WHICH exercises (only "làm bài tập"), write "Gia sư đã giao bài về nhà; nên ưu tiên " and then the kinds, chosen as for an empty list. When "homework" is empty: the recording holds no homework, so suggest WHICH KINDS of exercises to practise at home; the tutor keeps or changes them. 1 or 2 kinds, 60–150 characters: the first for "focus", the second for "other_gaps" (else for "to_check", else the kind of exercise done most in this lesson, from "topics"). Name a kind as the school book does ("dạng bài tìm x trong phân thức", "dạng chứng minh đường trung bình của tam giác") and add in plain words what the child should watch for, from its "mistake" ("nhớ nêu đủ hai trung điểm"). What you tell the child to do must be correct maths on its own: state the right rule or step, never the wrong one turned round (the pupil wrote the product of two powers with one exponent: "nhớ cộng các số mũ", not "nhớ giữ số mũ"); not sure of the right step: name the kind only. Start with "dạng" or "các dạng", small letter. A focus with "skill_unsure": no kind for it, use the topics of the lesson. Never say that the tutor set it, never a ready-made exercise, a number of exercises, an exercise number, a page, a book, a file, a day or a deadline: nobody said one. No numbers, letters or formulas.
- tips: each "seg" MUST be one of the candidate moments given, and the text must be about exactly that moment. did_well names ONE teaching skill from TEACHING SKILLS below in "skill" (its code): the one whose sign you can see in that moment's move and quote, never a skill the moment does not show. did_well.text: what the tutor did at that moment, naming the maths involved (1 sentence), then "Tốt vì " + why it helped THIS pupil with THIS step (1 sentence): apply the skill's reason to the maths of the moment, never copy the reason's wording. Choose the moment whose "pupil_next" best shows the pupil doing or saying something of their own, and say what the pupil then did. Nearly every lesson has one; leave did_well.text empty only if no candidate shows any skill. try_next and talk_more are for the NEXT lesson and are never about a mistake of the tutor's: do not mention, hint at or correct anything the tutor said wrong. Each is mainly ONE open question the tutor can put to the pupil, written as: a short reason to ask it, then, once and as its own sentence, 'Hỏi em: “…”'. The two must help with two DIFFERENT things, at two different moments. try_next.text works on "focus" (or, without one, the first of "other_gaps"), at one of its "tutor_segs": a question that makes the pupil find or explain the step they get wrong, without giving the answer, then "Câu này giúp " + what it changes in the gap; "skill" "". When "focus" has "skill_unsure" (two possible causes), the question must tell the two apart: after the pupil's answer the tutor knows which one it is; then "Câu này cho bạn biết em vướng ở " + the two causes in plain words. talk_more.text works on the NEXT gap, the first of "other_gaps" that try_next did not take, at one of its "tutor_segs"; the question is asked in the way of one teaching skill this lesson showed little of, another than did_well's (its code in "skill"), and then what the pupil gains. Only when there is no second gap: a question that grows that teaching skill on another topic of the lesson than try_next's.
- Never write a segment number ("đoạn 14"): the app shows the time itself.
- Never say anything about the child's attention, memory, mood, ability or any condition (no "mất tập trung", "hay quên", "thông minh").
- In tips write formulas with real superscripts and signs: a² − b², (a − b)³. No "^", no "*".
TEACHING SKILLS (code · Vietnamese name · sign in the lesson · reason; teaching-skill-map.md, 2026-12-13):
B1 · Để em thử trước · tutor gives a task and waits or only prompts before any hint · em tự xây bước giải nên nhớ lâu, vật lộn một chút là một phần của việc học
B2 · Hỏi câu dẫn dắt · an open why/how/what-next question instead of telling; a yes/no question ("có … không?") does not count · câu hỏi buộc em suy luận và cho bạn thấy em đang ở đâu
B3 · Để em giải thích · tutor asks the pupil to explain or retell the method · giải thích giúp em chuyển từ chép sang hiểu và luyện cách nói toán
B4 · Kiểm tra em hiểu chưa · a short similar question before moving on, not just "hiểu chưa?" · câu kiểm tra thật lộ ra lỗ hổng trước khi nó lớn
C1 · Tìm nguyên nhân lỗi trước khi sửa · asks how the pupil got the wrong result · sửa đúng nguyên nhân thì lỗi không quay lại
C2 · Chỉ ra dòng sai để em tự sửa · points to the wrong step, the pupil corrects it · em tự sửa nên em nhớ lâu hơn khi bạn chỉ gợi ý nhỏ
A1 · Mở đầu bằng ôn nhanh · early in the lesson the pupil recalls last lesson's work · nhớ lại từ trí nhớ giúp kiến thức bám lâu và lộ chỗ đã quên
A2 · Nói rõ mục tiêu buổi học · says what the pupil will be able to do · mục tiêu rõ giữ cả hai tập trung vào lỗ hổng quan trọng
A3 · Chia nhỏ bước, làm mẫu một bài · one worked example, then the pupil does the next · ý mới dễ nắm hơn khi đi từng bước
A4 · Em tự tóm tắt cuối buổi · the pupil says what was learned · tóm tắt vừa là ôn vừa cho bạn biết em nhớ được gì
D1 · Hiểu bản chất trước công thức · explains why a rule holds before drilling it · em hiểu thì tự dựng lại được công thức khi gặp dạng mới
E1 · Dạy em tự kiểm tra bài · prompts the pupil to check by substituting or to plan steps · tự kiểm tra giúp em giảm lỗi sơ ý
- check: exactly 2 NEW short problems for the focus misunderstanding, then exactly 1 for each "to_check" skill (seen once today: the tutor checks at the next lesson's opening whether it is a gap), with answers, in SymPy syntax (* for times, ** for power); each item also has "skill": the skill it checks. [] if there is no focus and nothing to check."""


# Homework nobody set in the recording (decision 2026-12-16): Topi suggests the kinds of exercises. The words "Gợi ý luyện
# thêm" are put in by code, so a suggestion is never read as homework the tutor gave.
SUGGEST = "Gợi ý luyện thêm: "
_COUNT = r"(?:\d+|hai|ba|bốn|năm|sáu|bảy|tám|chín|mười)"
_INVENTED = re.compile(rf"\d|\b{_COUNT}(?: (?:đến|tới|hoặc) {_COUNT})? (?:bài|câu)\b|\b(?:trang|phiếu|nộp|file|tệp)\b|\bhạn (?:nộp|chót|là)\b"
                       r"|\b(?:vào|trước|đến|tới|tối|sáng|chiều) (?:thứ (?:hai|ba|tư|năm|sáu|bảy)|chủ nhật)\b|\bngày mai\b|\bbuổi sau\b"
                       r"|\b(?:gia sư|thầy|cô|bạn|anh|chị) (?:đã |có )?(?:giao|dặn)\b", re.I)


def short_name(title: str) -> str:
    """A skill name without its bracketed detail, first letter small unless it is a formula or a name."""
    s = re.split(r"\s*[(:;]", title.strip(), maxsplit=1)[0] or title.strip()
    return s[:1].lower() + s[1:]


def suggest_homework(text: str, gaps: list[dict], problems: list[dict], dropped: list) -> str:
    """The suggestion as the report shows it, "" when the lesson gives nothing to suggest from. A text that names what
    nobody said (an exercise number, a count, a page, a deadline) is replaced by one made from the skills' names."""
    text = re.sub(r"^\s*(?:gợi ý(?: luyện thêm)?|luyện thêm|con nên luyện(?: thêm)?)\s*[:,]?\s*", "", text or "", flags=re.I).strip()
    if text and (text == NO_HW or "chưa ghi nhận" in text):
        text = ""
    if text and _INVENTED.search(text):
        dropped.append({"step": "S4", "label": "zalo.homework", "reason": "suggestion_names_what_nobody_said"})
        text = ""
    if not text:
        names = [short_name(g["title"]) for g in gaps if not g.get("names") and g["role"] in ("focus", "next")][:2]
        if not names:
            known = skill_map.by_id()
            nodes = [p.get("skill_node") for p in problems if p.get("phase") in ("practise", "teach", "review")]
            names = [short_name(known[n]["name_vi"]) for n in sorted({n for n in nodes if n in known}, key=lambda n: (-nodes.count(n), n))[:1]]
        if not names:
            return ""
        text = "dạng bài về " + " và ".join(names)
    return shorten(SUGGEST + text[:1].lower() + text[1:])


MAX_DONE_ALONE = 8
NO_NOTE = "Không có nhận xét thêm."  # the live app's own wording for a note with nothing to say


def done_alone(problems: list[dict], chains: dict, most: int = MAX_DONE_ALONE) -> list[dict]:
    """Decision 2026-12-18: the pupil's steps the chains judged right with no help just before, the only things the
    parent note may praise. An own mistake fixed (the pupil's wrong move, then the pupil right) comes first."""
    topic = {p["id"]: p.get("topic") for p in problems}
    fixes, rest = [], []
    for pid, c in chains.items():
        ch = c.get("chain") or []
        for k, m in enumerate(ch):
            if m.get("actor") != "pupil" or m.get("move") not in ("attempt", "answer") or not_on_own(ch, k):
                continue
            fixed = k > 0 and ch[k - 1].get("actor") == "pupil" and ch[k - 1].get("correct") in (False, "partial")
            (fixes if fixed else rest).append({"topic": topic.get(pid), "seg": m["seg"], "quote": m.get("quote", "")[:120],
                                               "fixes_own_mistake": fixed})
    fixes.sort(key=lambda x: x["seg"])
    rest.sort(key=lambda x: x["seg"])
    room = max(0, most - len(fixes))
    return fixes[:most] + (rest[::max(1, -(-len(rest) // room))][:room] if room else [])


def asked_at_a_step(problems: list[dict], chains: dict, most: int = 3) -> list[dict]:
    """Decision 2026-12-19: the pupil's questions that name the step they are stuck on, the only ones worth praise."""
    topic = {p["id"]: p.get("topic") for p in problems}
    out = {m["seg"]: {"topic": topic.get(pid), "seg": m["seg"], "quote": m.get("quote", "")[:120]}
           for pid, c in chains.items() for m in c.get("chain") or [] if asks_at_a_step(m)}
    return [out[i] for i in sorted(out)][:most]


def no_question_praise(text: str, dropped: list, asked: list[dict]) -> str:
    """Decisions 2026-12-18 and 2026-12-19: a sentence of the parent note that praises con for asking stays only when
    con asked about a named step and the sentence says which; the practice part always stays."""
    parts = [s for s in re.split(r"(?<=[.!?;])\s+", text or "") if s]
    keep = [s for s in parts if "cần luyện" in s.lower() or not praises_a_question(s)
            or (asked and praises_a_named_question(s))]
    if len(keep) < len(parts):
        dropped.append({"step": "S4", "label": "zalo.notes", "reason": "praise_is_a_question"})
    return " ".join(keep)


async def s4(llm: LLM, model: str, problems: list[dict], gaps: list[dict], synth: dict, chains: dict,
             homework: list[dict], segments: list[dict]) -> tuple[dict, list]:
    cands = []
    for pid, c in chains.items():
        chain = c.get("chain") or []
        for i, m in enumerate(chain):
            if m["actor"] == "tutor":
                # What the pupil did next in the same problem: without it the writer cannot tell a move that worked.
                nxt = next((x for x in chain[i + 1:i + 4] if x["actor"] != "tutor"), None)
                cands.append({"seg": m["seg"], "t": _t(segments[m["seg"]].get("start", 0)), "move": m["move"], "quote": m.get("quote", ""),
                              "pupil_next": {"move": nxt["move"], "quote": nxt.get("quote", "")} if nxt else None})
    # The tutor's own slips are not sent to the writer: the transcript is by machine and may be wrong, and the tutor sees
    # a slip when the formula comes back (Khanh, 2026-12-13). They stay in the result's tutor_errors.
    shown = [g for g in gaps if g["role"] not in ("watch", "check")]

    def near(g: dict) -> list[int]:
        """The tutor's turns at the gap's moments: where a question about this gap belongs."""
        at = {m.get("seg") for m in g.get("moments") or []}
        return sorted({c["seg"] for c in cands if any(isinstance(a, int) and abs(a - c["seg"]) <= 2 for a in at)})[:8]
    def brief(g: dict) -> dict:
        """What the writer gets of a gap. An open name (S39) goes as two possibilities, never as one skill."""
        open_name = {"skill_unsure": [x["title"] for x in g["names"]]} if g.get("names") else {"skill": g["title"]}
        return {**open_name, "mistake": g["mistake"], "tutor_segs": near(g)}
    payload = {"topics": [p.get("topic") for p in problems if p.get("phase") != "off_topic"],
               "focus": next((brief(g) for g in gaps if g["role"] == "focus"), None),
               "other_gaps": [brief(g) for g in shown if g["role"] != "focus"],
               "to_check": [{"skill": g["title"], "mistake": g["mistake"]} for g in gaps if g["role"] == "check"],
               "habits": [h.get("what") for h in synth.get("habits") or []],
               "done_alone": done_alone(problems, chains),
               "asked_at_a_step": asked_at_a_step(problems, chains),
               "homework": [{"task": t.get("task"), "due": t.get("due")} for t in homework],
               # r2 fix: candidates spread over the whole lesson (the first 120 had cut tips off after ~0:52).
               "candidate_moments": sorted(cands, key=lambda c: c["seg"])[:: max(1, len(cands) // 120 + (len(cands) % 120 > 0))]}
    out = await llm(None, model=model, feature="topi2_write", system=S4_SYSTEM, temperature=0.3,
                    prompt=json.dumps(payload, ensure_ascii=False))
    out = out if isinstance(out, dict) else {}
    dropped = []
    cand_segs = {c["seg"]: c for c in cands}
    tips = {}
    for k in ("did_well", "try_next", "talk_more"):
        v = (out.get("tips") or {}).get(k) or {}
        if isinstance(v, dict) and v.get("text") and v.get("seg") in cand_segs:
            text = re.sub(r"[,;]?\s*hãy hỏi[^.:“]{0,30}:\s*Hỏi em:", ". Hỏi em:", tidy(clean(v["text"])))  # "hãy hỏi: Hỏi em:"
            tips[k] = {"text": text, "seg": v["seg"], "quote": cand_segs[v["seg"]]["quote"],
                       "t": cand_segs[v["seg"]]["t"]}
            code = str(v.get("skill") or "").strip().upper()
            if k != "try_next" and code in TEACHING_SKILLS:
                # Skill map (teaching-skill-map.md): the tutor sees which skill and why, not only what.
                tips[k]["skill"] = code
                tips[k]["text"] = f"{TEACHING_SKILLS[code]}: {tips[k]['text']}"
        elif v:
            dropped.append({"step": "S4", "label": f"tips.{k}", "reason": "seg_not_a_candidate_moment"})
    z = out.get("zalo") or {}
    zalo = {k: shorten(clean(" ".join(str(z.get(k) or "").split()))) for k in ("content", "homework", "notes")}
    zalo["notes"] = no_question_praise(zalo["notes"], dropped, payload["asked_at_a_step"])
    if zalo["notes"] and not payload["done_alone"] and not payload["asked_at_a_step"] and not (payload["focus"] or {}).get("skill"):
        # nothing done alone and no topic to practise: the note could only be praise nobody earned
        dropped.append({"step": "S4", "label": "zalo.notes", "reason": "praise_without_a_step_done_alone"})
        zalo["notes"] = ""
    # Never empty: the live backend (TopiReportDraft.From) throws the WHOLE report away when the note is blank.
    zalo["notes"] = zalo["notes"] or NO_NOTE
    source = "heard" if homework else None
    if homework and re.match(r"(?:các )?dạng\b", zalo["homework"]):
        # set without saying which exercises: the model gave only the kinds, the lead-in says the tutor set homework
        zalo["homework"] = shorten("Gia sư đã giao bài về nhà; nên ưu tiên " + zalo["homework"])
    if not homework:
        zalo["homework"] = suggest_homework(zalo["homework"], shown, [p for p in problems if p.get("phase") != "off_topic"], dropped)
        source = "suggested" if zalo["homework"] else None
        zalo["homework"] = zalo["homework"] or NO_HW
    check = []
    for c in out.get("check") or []:
        if not str(c.get("say") or "").strip():
            continue
        ok = mathcheck.verify(c.get("problem"), c.get("answer"))
        if ok is False and _readable(c.get("problem"), c.get("answer")):
            dropped.append({"step": "S4", "label": "check", "reason": "sympy_wrong_answer"})
            continue
        # r9: inequalities, geometry and radical equations are not SymPy-readable; they were all dropped, so three
        # of five lessons had no check question (round 8). Keep them, marked unchecked, for the tutor to read.
        check.append(dict(c, checked=bool(ok)))
    check = check[:2 + MAX_CHECKS]
    return {"zalo": zalo, "homework_source": source, "tips": tips, "check": check, "ids_left": any(has_ids(v) for v in zalo.values())}, dropped


def _secs(t) -> float:
    try:
        h, m, x = (int(v) for v in str(t).split(":"))
        return h * 3600 + m * 60 + x
    except Exception:  # noqa: BLE001
        return -1e9


def vote(runs: list[dict], need: Optional[int] = None) -> dict:
    """r7c: keep a gap shown in at least `need` of the runs (default: a majority). Gaps of different runs are the SAME
    gap when they have the same skill code, or cite a moment within ±20 s of each other under codes no single run lists apart: Luna filed the same
    error under N8.08 in one run and N9.04 in another (H9HG, round 7b), so a vote by code found no majority. A cluster
    is shown if it is in `need` runs and shown (not watch) in at least one; its code is the most frequent; the focus
    is the cluster with most focus votes, then most runs, then most moments. A tutor error is kept if a sure, shown
    error is reported at about the same moment (±20 s) in a majority."""
    from collections import Counter
    n = len(runs)
    need = need or (n // 2 + 1)

    def ts(g):
        return [m.get("t_s") if m.get("t_s") is not None else _secs(m.get("t")) for m in g.get("moments") or []]
    clusters: list[dict] = []
    nodes = [{g["node"] for g in list(r["plan"]["gaps"]) + list(r["plan"].get("watch") or [])} for r in runs]

    def same_gap(c, k, g, tg) -> bool:
        # 2026-12-13: two skills that one run lists apart are two gaps, even when one moment shows both. "Any shared
        # moment" alone swallowed N8.07 into N8.05 on G8-1211 although all three runs had named both.
        if any(g["node"] in nodes[j] or x["node"] in nodes[k] for j, x in c["items"]):
            return False
        return any(abs(a - b) <= 20 for a in tg for b in c["t"])
    for k, r in enumerate(runs):
        for g in list(r["plan"]["gaps"]) + list(r["plan"].get("watch") or []):
            tg = ts(g)
            hit = (next((c for c in clusters if any(x["node"] == g["node"] for _, x in c["items"])), None)
                   or next((c for c in clusters if same_gap(c, k, g, tg)), None))
            if hit is None:
                hit = {"t": [], "items": []}
                clusters.append(hit)
            hit["t"] += tg
            hit["items"].append((k, g))
    gaps, checks = [], []
    for c in clusters:
        rs = {k for k, _ in c["items"]}
        if all(g["role"] == "watch" for _, g in c["items"]):
            continue
        # r8: the code is the one most runs gave; a tie goes to the skill of the problems the moments sit in
        # (H9HG round 7c: one error coded N8.08 and N9.04).
        votes_n = Counter(g["node"] for _, g in c["items"])
        for k, g in c["items"]:
            pinfo = {p["id"]: p.get("skill_node") for p in (runs[k].get("map") or {}).get("problems") or []}
            for r in g.get("refs") or []:
                if pinfo.get(r.split("#")[0]) == g["node"]:
                    votes_n[g["node"]] += 0.5
        node = votes_n.most_common(1)[0][0]
        # S39, 2026-12-13: runs that meet at one moment but file it under different skills agree on WHERE the pupil is
        # stuck, not on WHAT. With no code given by `need` runs the gap keeps the two likeliest names, open.
        named = len({k for k, g in c["items"] if g["node"] == node}) >= need
        names = [] if named else [{"node": x, "title": next(g.get("title") or x for _, g in c["items"] if g["node"] == x)}
                                  for x, _ in votes_n.most_common(2)]
        shown_runs = {k for k, g in c["items"] if g["role"] in ("focus", "next")}
        if len(rs) < need or not shown_runs:
            best = max((g for _, g in c["items"]), key=lambda g: len(g.get("moments") or []))
            checks.append(dict(best, node=node, role="check", votes=len(rs), **({"names": names} if len(names) > 1 else {})))
            continue
        best = max((g for _, g in c["items"] if g["node"] == node), key=lambda g: len(g.get("moments") or []))
        if len(names) > 1:
            best = dict(best, names=names)
        gaps.append(dict(best, votes=len(rs), _focus=sum(1 for _, g in c["items"] if g["role"] == "focus"),
                         _moments=len({round(t) for t in c["t"]})))
    gaps.sort(key=lambda g: (-g["_focus"], -g["votes"], -g["_moments"]))
    # r10b: the same code twice (H9HG round 10: N9.04 as focus and as next) is one gap; keep the first, add moments
    seen: dict = {}
    for g in list(gaps):
        if g["node"] in seen:
            k0 = seen[g["node"]]
            k0["moments"] = sorted(list(k0.get("moments") or []) + [m for m in g.get("moments") or [] if m not in (k0.get("moments") or [])],
                                   key=lambda m: _secs(m.get("t")))
            gaps.remove(g)
        else:
            seen[g["node"]] = g
    for i, g in enumerate(gaps):
        g["role"] = "focus" if i == 0 and g["_focus"] else "next"
        g.pop("_focus"); g.pop("_moments")
    focus = gaps[0]["node"] if gaps and gaps[0]["role"] == "focus" else None
    shown_nodes = {g["node"] for g in gaps}
    checks = sorted((c for c in checks if c["node"] not in shown_nodes), key=lambda g: (-g["votes"], -len(g.get("moments") or [])))
    gaps += checks[:MAX_CHECKS]
    errs = [[e for e in r.get("tutor_errors") or [] if e.get("show", True)] for r in runs]
    kept = []
    for e in (errs[0] if errs else []) + [e for es in errs[1:] for e in es]:
        t = e.get("seg")
        votes = sum(1 for es in errs if any(abs((x.get("_t") or 0) - (e.get("_t") or 0)) <= 20 for x in es))
        if votes >= need and not any(abs((k.get("_t") or 0) - (e.get("_t") or 0)) <= 20 for k in kept):
            kept.append(dict(e, votes=votes))
    base = next((r for r in runs if any(g["role"] == "focus" and g["node"] == focus for g in r["plan"]["gaps"])), runs[0])
    return dict(base, plan=dict(base["plan"], gaps=gaps), tutor_errors=kept, votes={"runs": n, "need": need})


async def run_voted(client, segments: list[dict], grade: Optional[int], *, model: str, n: int = 3,
                    llm: LLM = generate_json) -> dict:
    runs = list(await asyncio.gather(*(run(client, segments, grade, model=model, llm=llm) for _ in range(n))))
    for r in runs:
        for e in r.get("tutor_errors") or []:
            e["_t"] = segments[e["seg"]].get("start", 0) if isinstance(e.get("seg"), int) and e["seg"] < len(segments) else 0
    out = vote(runs)
    out["runs"] = runs
    return out


async def run(client, segments: list[dict], grade: Optional[int], *, model: str, llm: LLM = generate_json) -> dict:
    lesson_map, d1 = await s1(llm, model, segments, grade)
    probs = [p for p in lesson_map["problems"] if p.get("phase") != "off_topic"]
    chains, d2 = await s2(llm, model, segments, grade, probs)
    d2 += await s2b(llm, model, segments, grade, probs, chains)
    d2 += verify_statuses(probs, chains)
    d2 += derive_help(chains)
    synth, d3 = await s3(llm, model, probs, chains)
    gaps = rank(synth, chains, segments, grade)
    written, d4 = await s4(llm, model, probs, gaps, synth, chains, lesson_map["homework_tasks"], segments)
    terr = [dict(e, t=_t(segments[e["seg"]].get("start", 0)), problem=pid) for pid, c in chains.items() for e in c.get("tutor_errors") or []]
    return apply_rulebook({"version": VERSION, "model": model, "map": lesson_map, "chains": chains, "synthesis": synth,
            "plan": {"gaps": [g for g in gaps if g["role"] != "watch"], "watch": [g for g in gaps if g["role"] == "watch"],
                     "check": written["check"]},
            "tutor_errors": terr, "habits": synth.get("habits"), "slips": synth.get("slips"),
            "report": {"zalo": written["zalo"], "homework_source": written["homework_source"]}, "tips": written["tips"], "dropped": d1 + d2 + d3 + d4}, segments)
