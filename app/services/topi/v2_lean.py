"""Topi v2 lean (round 12): the same analysis and the same code checks as v2, with fewer and smaller Luna calls.

Measured on U29 (toptutor-main, 2026-12-10): v2 made 68 calls and spent USD 0.076 a run, 61% of it in S2 (one call
per problem). Every S1 and S2 call carried the full skill list (28,000 characters with each skill's signs), so the
prompt was 20 times the transcript. Here:
- S1 and S2 get a compact skill list (code and name only); S2 only the strands its problems use, 4 grades down.
- S2 and S2b run as ONE call for up to 5 consecutive problems: the chain of moves and the tutor's maths together.
- S3 gets only the moves it can cite.
The code checks (_check_chain, _check_tutor_errors, verify_statuses, derive_help, rank, apply_rulebook) are v2's.
"""
import asyncio
import logging
from typing import Optional

from . import minutes, skill_map
from .llm import generate_json
from . import v2
from .v2 import LLM

logger = logging.getLogger(__name__)

VERSION = "topi-v2.0-r12e-lean"
SPARE_TURNS = 4  # spare_pupil: how many turns a tutor's wrong rule spoils
WINDOW_PROBLEMS = int(__import__("os").environ.get("TOPI_LEAN_WINDOW", "1"))  # problems per call; 1 = one call per problem
WINDOW_SEGMENTS = 200


def compact_nodes(grade: Optional[int], strands: Optional[set] = None, grades_down: Optional[int] = None) -> str:
    out = []
    for n in skill_map.for_grade(grade):
        if strands and n["id"][0] not in strands:
            continue
        if grades_down is not None and isinstance(grade, int) and n["grade"] < grade - grades_down:
            continue
        out.append(f'{n["id"]} — {n["name_vi"]}')
    return "\n".join(out)


LEAN_SYSTEM = ("You analyse SEVERAL consecutive problems of one recorded 1:1 maths lesson in Vietnamese. For EACH problem "
               "listed in the prompt, do job A and job B on that problem's own segment range only.\n\n"
               "JOB A — the problem's chain of moves. Its rules:\n" + v2.S2_SYSTEM +
               "\n\nJOB B — the tutor's mathematics in the same problem. Its rules:\n" + v2.S2B_SYSTEM +
               "\n\nFINAL OUTPUT FORMAT (it replaces the output formats above): ONE JSON object, no markdown: "
               '{"problems": [{"id": "<problem id as listed>", "chain": [<job A moves>], "unclear": [<segment indices>], '
               '"tutor_errors": [<job B errors>]}]}, one entry per listed problem, in the order listed. '
               "Cite only segments inside that problem's range.")


def windows(problems: list[dict], n_seg: int) -> list[list[dict]]:
    out, cur = [], []
    for p in sorted(problems, key=lambda p: p["start_seg"]):
        if cur and (len(cur) >= WINDOW_PROBLEMS or min(n_seg, p["end_seg"] + 3) - cur[0]["start_seg"] > WINDOW_SEGMENTS):
            out.append(cur)
            cur = []
        cur.append(p)
    if cur:
        out.append(cur)
    return out


def spare_pupil(pid: str, chain: list[dict], terr: list[dict], dropped: list) -> None:
    """Where the tutor may be the one who is wrong, the pupil gets no error for it. On G8-1211 the tutor misremembered
    (a - b)², told the pupil it was "ngược" and gave in half a minute later; all eight analyses that named the skill
    used that exchange as the pupil's mistake, though job B had often flagged the formula (three blind Opus readings
    and the transcript, 2026-12-13). An unsure flag counts for its own turn: when it is not clear who is wrong, nobody is
    blamed. Only a SURE wrong RULE spoils the exchange it starts (the next SPARE_TURNS turns): with unsure ones too, a
    clear "-2 + 3" of the pupil's was lost. Rule 8b of the chain prompt covers the rest of the exchange."""
    for e in terr:
        reach = SPARE_TURNS if e.get("sure") and not (e.get("claimed") or "").strip() else 0
        for m in chain:
            if not 0 <= m["seg"] - e["seg"] <= reach:
                continue
            blamed = (m.get("corrects") or "").strip() or (m["actor"] == "pupil" and m.get("correct") in (False, "partial"))
            if not blamed:
                continue
            m["corrects"] = ""
            if m["actor"] == "pupil":
                m["correct"], m["unclear"], m["what_wrong"] = None, True, ""
            dropped.append({"step": "S2", "label": f"{pid}@{m['seg']}", "reason": "tutor_may_be_wrong_here"})


async def s2_lean(llm: LLM, model: str, segments: list[dict], grade: Optional[int], problems: list[dict],
                  concurrency: int = 6) -> tuple[dict, list]:
    known = skill_map.by_id()
    sem = asyncio.Semaphore(concurrency)
    dropped: list = []
    chains: dict = {}

    async def one(win: list[dict]) -> None:
        a = win[0]["start_seg"]
        b = min(len(segments), max(p["end_seg"] for p in win) + 3)
        strands = {p["skill_node"][0] for p in win if p.get("skill_node")} or None
        nodes = compact_nodes(grade, strands, grades_down=4)
        listing = "\n".join(f"- {p['id']}: {p.get('topic')} (giai đoạn {p.get('phase')}), đoạn {p['start_seg']}–"
                            f"{min(len(segments) - 1, p['end_seg'] + 2)}" for p in win)
        async with sem:
            out = await llm(None, model=model, feature="topi2_lean_chain", system=LEAN_SYSTEM, temperature=0.1,
                            prompt=f"Nút kỹ năng:\n{nodes}\n\nLớp: {grade}\n\nCác bài:\n{listing}\n\nĐoạn:\n{v2._segs(segments, a, b)}")
        out = out if isinstance(out, dict) else {}
        got = {str(x.get("id")): x for x in out.get("problems") or [] if isinstance(x, dict)}
        for p in win:
            x = got.get(p["id"]) or {}
            if not x:
                dropped.append({"step": "S2", "label": p["id"], "reason": "problem_missing_in_window"})
            lo, hi = p["start_seg"], min(len(segments), p["end_seg"] + 3) - 1
            chain = v2._check_chain(p["id"], x.get("chain") or [], x.get("unclear") or [], lo, hi, segments, known, dropped)
            terr = v2._check_tutor_errors(p["id"], x.get("tutor_errors") or [], lo, hi + 1, segments, dropped)
            spare_pupil(p["id"], chain, terr, dropped)
            chains[p["id"]] = {"chain": chain, "tutor_errors": terr}
    await asyncio.gather(*(one(w) for w in windows(problems, len(segments))))
    return chains, dropped


async def _analyse(client, segments: list[dict], grade: Optional[int], model: str, llm: LLM) -> dict:
    """S1-S3 and the code's ranking: what happened and which gaps it shows. No text for anyone yet."""
    full_list = skill_map.prompt_list(grade)
    short_list = compact_nodes(grade)

    async def llm_s1(c, **kw):
        # S1 is v2's; only its skill list is swapped for the compact one.
        if kw.get("feature") == "topi2_map":
            kw["prompt"] = kw["prompt"].replace(full_list, short_list).replace("(id — tên — dấu hiệu)", "(id — tên)")
        return await llm(c, **kw)
    lesson_map, d1 = await v2.s1(llm_s1, model, segments, grade)
    probs = [p for p in lesson_map["problems"] if p.get("phase") != "off_topic"]
    chains, d2 = await s2_lean(llm, model, segments, grade, probs)
    d2 += v2.verify_statuses(probs, chains)
    d2 += v2.derive_help(chains)
    synth, d3 = await v2.s3(llm, model, probs, chains, compact=True)
    gaps = v2.rank(synth, chains, segments, grade)
    terr = [dict(e, t=v2._t(segments[e["seg"]].get("start", 0)), problem=pid) for pid, c in chains.items() for e in c.get("tutor_errors") or []]
    return {"map": lesson_map, "chains": chains, "synthesis": synth, "tutor_errors": terr, "dropped": d1 + d2 + d3,
            "plan": {"gaps": [g for g in gaps if g["role"] != "watch"], "watch": [g for g in gaps if g["role"] == "watch"]}}


async def _finish(a: dict, segments: list[dict], model: str, llm: LLM) -> dict:
    """The texts, written once from the gaps that stand."""
    probs = [p for p in a["map"]["problems"] if p.get("phase") != "off_topic"]
    homework, synth, shown = a["map"]["homework_tasks"], a["synthesis"], a["plan"]["gaps"]
    (written, d4), (mins, d5) = await asyncio.gather(
        v2.s4(llm, model, probs, shown + a["plan"]["watch"], synth, a["chains"], homework, segments),
        minutes.write(llm, model, segments, probs, shown, homework, v2._segs(segments, 0, len(segments)), a["chains"]))
    for i, g in enumerate(shown):
        g["rank"] = i + 1  # a voted gap brings the rank of its own run; the app sorts by it
        if g.get("names"):
            # The app shows the title as it is; older builds know no "names".
            g["title"] = "Chưa chắc: " + " hoặc ".join(v2.short_name(x["title"]) for x in g["names"])
    out = {"version": VERSION, "model": model, "map": a["map"], "chains": a["chains"], "synthesis": synth,
           "plan": dict(a["plan"], check=written["check"]),
           "tutor_errors": a["tutor_errors"], "habits": synth.get("habits"), "slips": synth.get("slips"),
           "report": {"zalo": written["zalo"], "homework_source": written["homework_source"]}, "minutes": mins, "tips": written["tips"], "dropped": a["dropped"] + d4 + d5}
    if a.get("votes"):
        out["votes"] = a["votes"]
        # The app reads the plan, not the votes: it says so when fewer analyses than planned were made.
        out["plan"]["runs"] = {"read": a["votes"]["runs"], "asked": a["votes"]["asked"]}
    v2.apply_rulebook(out, segments)
    for g in out["plan"]["gaps"]:
        if g.get("names"):
            g["node"], g["level"] = None, "open"  # an open name counts for no skill in the pupil's profile
            g.pop("star", None)
    return out


def _open_gap(runs: list[dict]) -> Optional[dict]:
    """Two runs or more each saw a first gap, but not the same one and not at the same moment: show the two best
    supported as one gap with an open name instead of an empty screen (S39). Where most runs saw none, none is shown."""
    firsts = [g for x in runs for g in x["plan"]["gaps"] if g["role"] == "focus"]
    best: dict = {}
    for g in sorted(firsts, key=lambda g: (-(g.get("episodes") or 0), -len(g.get("moments") or []))):
        best.setdefault(g["node"], g)
    if len(firsts) < 2 or len(best) < 2:
        return None
    a, b = list(best.values())[:2]
    moments = sorted(a["moments"] + [m for m in b["moments"] if m not in a["moments"]], key=lambda m: m.get("seg") or 0)
    return dict(a, role="focus", votes=2, moments=moments, names=[{"node": g["node"], "title": g["title"]} for g in (a, b)],
                mistake=" ".join(x if x.endswith((".", "?", "!")) else x + "." for x in (a["mistake"].strip(), b["mistake"].strip()) if x))


def _rebase(gaps: list[dict], chains: dict) -> None:
    """A voted gap may come from another run, whose problem ids are not the ones stored: point its refs at the stored
    chains, by the turn of each moment (the chat and the star rule follow refs). A moment they do not hold has no ref."""
    at: dict = {}
    for pid, c in chains.items():
        for k, m in enumerate(c.get("chain") or []):
            at.setdefault(m.get("seg"), f"{pid}#{k}")
    for g in gaps:
        g["refs"] = list(dict.fromkeys(at[m["seg"]] for m in g.get("moments") or [] if m.get("seg") in at))


async def run(client, segments: list[dict], grade: Optional[int], *, model: str, llm: LLM = generate_json) -> dict:
    return await _finish(await _analyse(client, segments, grade, model, llm), segments, model, llm)


async def run_voted(client, segments: list[dict], grade: Optional[int], *, model: str, n: int = 3,
                    llm: LLM = generate_json) -> dict:
    """The lesson analysed n times; a gap stands when most runs found it at the same moment, and only then are the
    report, tips and minutes written, once, from the gaps that stand. Measured 2026-12-13, how often two
    independent analyses name the same first gap: G8-1208 48% with one run, 100% with three; G8-1211, where one sign
    error fits three skills, 19% and 22%. A run that fails is tried once
    more, then left out (plan.runs says how many were made); with one left, it stands alone."""
    if n <= 1:
        try:
            a = await _analyse(client, segments, grade, model, llm)
        except Exception as e:  # noqa: BLE001
            # One more try, as a failed run of a vote gets: a lost connection on one of ~30 calls must not cost the lesson.
            logger.warning("topi v2: lần đọc thất bại (%s), thử lại một lần", type(e).__name__)
            a = await _analyse(client, segments, grade, model, llm)
        return await _finish(a, segments, model, llm)
    got = await asyncio.gather(*(_analyse(client, segments, grade, model, llm) for _ in range(n)), return_exceptions=True)
    runs = [x for x in got if isinstance(x, dict)]
    for _ in range(n - len(runs)):
        # One more try for each analysis that failed (a lost connection), one at a time: a vote of one is no vote.
        try:
            runs.append(await _analyse(client, segments, grade, model, llm))
        except Exception as e:  # noqa: BLE001
            logger.warning("topi v2: một lần đọc thất bại hai lần (%s)", type(e).__name__)
    if not runs:
        raise next(x for x in got if isinstance(x, BaseException))
    if len(runs) == 1:
        return await _finish(dict(runs[0], votes={"runs": 1, "need": 1, "asked": n}), segments, model, llm)
    for x in runs:
        for e in x["tutor_errors"]:
            e["_t"] = segments[e["seg"]].get("start", 0)
    out = v2.vote(runs, need=2)
    _rebase(out["plan"]["gaps"], out["chains"])
    # v2.vote keeps a gap only one run saw as "to check"; the app lists every plan gap, so it goes to watch here
    # (Khanh, 2026-12-13: only what at least two runs found).
    alone = [dict(g, role="watch") for g in out["plan"]["gaps"] if g["votes"] < 2]
    out["plan"]["gaps"] = [g for g in out["plan"]["gaps"] if g["votes"] >= 2]
    if not any(g["role"] == "focus" for g in out["plan"]["gaps"]):
        # The vote can leave a lesson with no first gap although the runs agree that there is one (G8-1211, 2 of 5).
        first = next((g for g in out["plan"]["gaps"] if g["role"] == "next" and not g.get("far_below")), None)
        if first:
            first["role"] = "focus"
            out["plan"]["gaps"].sort(key=lambda g: g is not first)
        elif not any(g["role"] == "next" for g in out["plan"]["gaps"]) and (g := _open_gap(runs)):
            _rebase([g], out["chains"])
            named = {x["node"] for x in g["names"]}
            out["plan"]["gaps"] = [g] + [x for x in out["plan"]["gaps"] if x["node"] not in named]
            alone = [x for x in alone if x["node"] not in named]
    shown = {g["node"] for g in out["plan"]["gaps"]}
    out["plan"]["watch"] = alone + [g for g in out["plan"]["watch"] if g["node"] not in shown | {a["node"] for a in alone}]
    out["votes"] = {"runs": len(runs), "need": 2, "asked": n,
                    "each": [[{"node": g["node"], "role": g["role"]} for g in x["plan"]["gaps"]] for x in runs]}
    return await _finish(out, segments, model, llm)
