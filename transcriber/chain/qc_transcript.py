"""Quality checks on one lesson transcript from the CPU chain: clean, warn or hold, and where to look.

    python qc_transcript.py <transcript.json> <audio 16 kHz wav> <out.json> [vad .onnx]

Asked for by Michael in the meeting of 2026-11-30: "whenever you get a result back from a model, you have to do some
quality checks … either clean or not clean. If it's not clean, you need to know where to look." Input: turns
[{"start", "end", "spk" GS/HS, "text", "lp", "low"}] from transcribe_turns.py or chunk_worker.py (lp, low:
Gipformer's own confidence, optional). Voice detection: Silero VAD through sherpa-onnx, local.
Every limit below is a first guess, set on L01–L03 (thirteenth-run notes); change them only with a run behind it.
Output holds times and counts only, no words, so a summary can go in the repo; the transcript itself cannot.
Verdict: hold (no report; a person looks) if any hold check fails; warn (report with a note to the tutor) if a warn
check fails; else clean.
"""
import json
import re
import sys
import unicodedata
import zlib

import numpy as np
import soundfile as sf

WIN = 300  # the 5-minute windows used for "where to look", the same as the app's upload parts
LIM = {
    "coverage_hold": 0.50, "coverage_warn": 0.80,   # share of detected speech that has a turn
    "gap_s": 60,                                     # detected speech with no turn, seconds in a row
    "empty_share": 0.10, "empty_min_s": 1.5,         # turns of 1.5 s+ with no text (2026-12-02: decoding in 30 s
                                                     # pieces leaves short turns empty, their words in a neighbour)
    "tandem": 8,                                     # a phrase of 1-6 words said this many times back to back: a loop
                                                     # (teachers repeat a line 2-5 times; L01-L03 had no run over 5)
    "loop_cover": 0.5,                               # or repeats cover half of a turn of 30+ words
    "same_turn_run": 3,                              # the same text (3+ words) in this many turns in a row
    "zlib_ratio": 5.0,                               # a window's text shrinks this much when zipped: a loop
                                                     # (normal maths teaching is 1.9-3.8 on L01-L03, not 2.4 as for Whisper)
    "syl_per_s": 8.0,                                # faster than people speak: words not said
    "bad_syllables": 0.05, "bad_turn_share": 0.25,   # not Vietnamese syllables, per turn and share of turns
    "mean_lp": -0.20,                                # a turn is unclear when its mean token log-probability is under this
                                                     # (2026-12-02, 30 s pieces, twentieth run: -0.20 flags 42 of 129
                                                     # turns, 67% badly heard, 28 of 46 bad turns caught; -0.30 only 18)
                                                     # (set 2026-12-01 on the hand-typed L02 06:00-16:00, score_words.py:
                                                     # 86% of flagged turns had half their words wrong, 30 of 58 such turns
                                                     # caught; the share of unsure tokens, 'low' over 0.15, caught 18 of 58)
    "unclear_window": 0.40, "unclear_lesson": 0.25,  # share of speaking time that is unclear
    "window_min_talk_s": 60,                         # a window is judged unclear only with this much talk in it
                                                     # (2026-12-02: a break with 15 s of talk was flagged)
    "tutor_share": (0.30, 0.95), "pupil_silent_s": 1200,
    "maths_per_hour": 20,
}
MATHS = ("bằng", "cộng", "trừ", "nhân", "chia", "phân số", "diện tích", "chiều cao", "chu vi", "tam giác",
         "hình", "phép tính", "kết quả", "đáp án", "bài toán", "số", "phần trăm", "mét", "xăng ti mét", "góc",
         "cạnh", "đường", "phương trình", "giá trị", "tổng", "hiệu", "tích", "thương")
ONSET = ("ngh", "ch", "gh", "gi", "kh", "ng", "nh", "ph", "qu", "th", "tr", "b", "c", "d", "đ", "g", "h", "k", "l",
         "m", "n", "p", "r", "s", "t", "v", "x", "")
SYL = re.compile(r"^(?:%s)[aăâeêioôơuưy]{1,3}(?:ch|ng|nh|c|m|n|p|t)?$" % "|".join(o for o in ONSET if o))
SYL0 = re.compile(r"^[aăâeêioôơuưy]{1,3}(?:ch|ng|nh|c|m|n|p|t)?$")


def mmss(s):
    return f"{int(s // 60):02d}:{int(s % 60):02d}"


def base(w):
    """Strip the five tone marks, keep ă â ê ô ơ ư đ."""
    d = unicodedata.normalize("NFD", w)
    d = "".join(c for c in d if c not in "̣̀́̃̉")
    return unicodedata.normalize("NFC", d)


def bad_syllable(w):
    if w.isascii() and len(w) <= 5:  # point names (abc, bc, m), units and English words, which tutors say
        return False
    b = base(w)
    return not (SYL.match(b) or SYL0.match(b))


def tandem(w):
    """Longest run of one phrase (1-6 words) said back to back, and the share of words inside repeats."""
    best, inside = 1, set()
    for n in range(1, 7):
        i = 0
        while i + 2 * n <= len(w):
            k = 1
            while w[i + k * n:i + (k + 1) * n] == w[i:i + n]:
                k += 1
            if k > 1:
                best = max(best, k)
                if k >= 3:  # a phrase said twice is a teacher reading a problem again (2026-12-02, L02 08:02)
                    inside.update(range(i, i + k * n))
                i += k * n
            else:
                i += 1
    return best, len(inside) / len(w) if w else 0


def vad(wav, model):
    """wav: a file, or a 16 kHz float32 array (the waiting line passes the lesson's audio it already decoded)."""
    import sherpa_onnx
    if isinstance(wav, str):
        a, sr = sf.read(wav, dtype="float32")
        a = a if a.ndim == 1 else a.mean(1)
    else:
        a, sr = np.asarray(wav, dtype=np.float32), 16000
    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = model
    cfg.silero_vad.threshold = 0.5
    cfg.silero_vad.min_silence_duration = 0.25
    cfg.silero_vad.min_speech_duration = 0.25
    cfg.sample_rate = sr
    v = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=len(a) / sr + 10)
    n = cfg.silero_vad.window_size
    segs = []
    for i in range(0, len(a) - n, n):
        v.accept_waveform(a[i:i + n])
        while not v.empty():
            segs.append((v.front.start / sr, v.front.start / sr + len(v.front.samples) / sr))
            v.pop()
    v.flush()
    while not v.empty():
        segs.append((v.front.start / sr, v.front.start / sr + len(v.front.samples) / sr))
        v.pop()
    return segs, len(a) / sr


def overlap(a0, a1, spans):
    return sum(max(0.0, min(a1, e) - max(a0, s)) for s, e in spans if e > a0 and s < a1)


def check(turns, wav, vad_model="silero_vad.onnx"):
    """All checks on one lesson; returns the result (verdict, flags, windows). Turn times are seconds into wav.
    wav may also be a .json {"audio_s", "speech"}: the speech already found, part by part (part_audio.py)."""
    turns = [dict(t) for t in turns]
    for t in turns:
        t["words"] = re.findall(r"[^\W_]+", t["text"].lower())
    if isinstance(wav, str) and wav.endswith(".json"):
        known = json.load(open(wav, encoding="utf-8"))
        speech, dur = [tuple(s) for s in known["speech"]], known["audio_s"]
    else:
        speech, dur = vad(wav, vad_model)
    tspans = [(t["start"], t["end"]) for t in turns if t["words"]]  # a turn with no text covers nothing
    flags = []

    def flag(check, level, value, where=None):
        flags.append({"check": check, "level": level, "value": value, "where": where or []})

    # K1 timestamps
    bad = [t for i, t in enumerate(turns) if t["end"] <= t["start"] or t["end"] > dur + 1
           or (i and t["start"] < turns[i - 1]["start"])]
    if bad:
        flag("K1 timestamps", "hold", f"{len(bad)} turns out of order, empty or past the audio",
             [mmss(t["start"]) for t in bad[:10]])
    # K2 coverage and gaps
    sp_total = sum(e - s for s, e in speech)
    covered = sum(overlap(s, e, tspans) for s, e in speech)
    cov = covered / sp_total if sp_total else 1.0
    if cov < LIM["coverage_warn"]:
        flag("K2 coverage", "hold" if cov < LIM["coverage_hold"] else "warn", f"{cov:.0%} of detected speech has a turn")
    gaps, run0, run1 = [], None, None
    for s, e in speech:
        if overlap(s, e, tspans) / (e - s) < 0.2:
            run0, run1 = (run0 if run0 is not None and s - run1 < 5 else s), e
            if run1 - run0 >= LIM["gap_s"] and (not gaps or gaps[-1][0] != run0):
                gaps.append([run0, run1])
            elif gaps and gaps[-1][0] == run0:
                gaps[-1][1] = run1
        else:
            run0 = None
    if gaps:
        flag("K2 speech without text", "warn", f"{len(gaps)} stretches of 60 s+", [f"{mmss(a)}–{mmss(b)}" for a, b in gaps])
    # K3 empty turns
    longer = [t for t in turns if t["end"] - t["start"] >= LIM["empty_min_s"]]
    empty = sum(not t["words"] for t in longer)
    if longer and empty / len(longer) > LIM["empty_share"]:
        flag("K3 empty turns", "warn", f"{empty} of {len(longer)} turns of {LIM['empty_min_s']} s+")
    # K4 loops
    loops = []
    for t in turns:
        k, cover = tandem(t["words"])
        if k >= LIM["tandem"] or (len(t["words"]) >= 30 and cover > LIM["loop_cover"]):
            loops.append(t["start"])
    runs, k = [], 1
    for a, b in zip(turns, turns[1:]):
        k = k + 1 if len(b["words"]) >= 3 and b["words"] == a["words"] else 1
        if k == LIM["same_turn_run"]:
            runs.append(b["start"])
    if loops or runs:
        flag("K4 loops", "hold", f"{len(loops)} turns repeat a phrase, {len(runs)} runs of identical turns",
             [mmss(x) for x in sorted(loops + runs)[:10]])
    # K5 too fast
    fast = [t for t in turns if t["end"] - t["start"] >= 1 and len(t["words"]) / (t["end"] - t["start"]) > LIM["syl_per_s"]]
    if fast:
        flag("K5 too fast to be speech", "warn", f"{len(fast)} turns", [mmss(t["start"]) for t in fast[:10]])
    # K6 not Vietnamese
    badturn = [t for t in turns if t["words"] and sum(map(bad_syllable, t["words"])) / len(t["words"]) > LIM["bad_syllables"]]
    nonempty = sum(1 for t in turns if t["words"])
    if nonempty and len(badturn) / nonempty > LIM["bad_turn_share"]:
        flag("K6 not Vietnamese", "warn", f"{len(badturn)} of {nonempty} turns")
    # K7 Gipformer unsure
    has_conf = any(t.get("lp") is not None for t in turns)
    unclear = [t for t in turns if t.get("lp") is not None and t["words"] and t["lp"] < LIM["mean_lp"]]
    talk = sum(t["end"] - t["start"] for t in turns if t["words"]) or 1
    unclear_s = sum(t["end"] - t["start"] for t in unclear)
    if has_conf and unclear_s / talk > LIM["unclear_lesson"]:
        flag("K7 unclear speech", "warn", f"{unclear_s / talk:.0%} of speaking time")
    # K8 speakers
    gs = sum(t["end"] - t["start"] for t in turns if t["spk"] == "GS")
    hs_starts = [0.0] + [t["start"] for t in turns if t["spk"] == "HS"] + [dur]
    share = gs / talk
    if not LIM["tutor_share"][0] <= share <= LIM["tutor_share"][1]:
        flag("K8 tutor share", "warn", f"tutor {share:.0%} of speaking time")
    silent = [(a, b) for a, b in zip(hs_starts, hs_starts[1:]) if b - a >= LIM["pupil_silent_s"]]
    if silent:
        flag("K8 pupil silent", "warn", f"{len(silent)} stretches of 20 min+", [f"{mmss(a)}–{mmss(b)}" for a, b in silent])
    # K9 maths
    text = " " + " ".join(" ".join(t["words"]) for t in turns) + " "
    maths = sum(text.count(f" {m} ") for m in MATHS)
    if maths / (dur / 3600) < LIM["maths_per_hour"]:
        flag("K9 few maths words", "warn", f"{maths / (dur / 3600):.0f} an hour")

    # where to look: 5-minute windows
    windows = []
    for w0 in np.arange(0, dur, WIN):
        w1 = min(dur, w0 + WIN)
        sp = overlap(w0, w1, speech)
        tw = [t for t in turns if w0 <= t["start"] < w1]
        wt = sum(t["end"] - t["start"] for t in tw if t["words"]) or 0
        un = sum(t["end"] - t["start"] for t in tw if t in unclear)
        txt = " ".join(" ".join(t["words"]) for t in tw).encode()
        ratio = len(txt) / len(zlib.compress(txt)) if len(txt) > 200 else 0
        clipped = [(max(s, w0), min(e, w1)) for s, e in speech if e > w0 and s < w1]
        row = {"window": f"{mmss(w0)}–{mmss(w1)}", "speech_s": round(sp),
               "covered": round(sum(overlap(s, e, tspans) for s, e in clipped) / sp, 2) if sp else None,
               "turns": len(tw), "unclear": round(un / wt, 2) if wt else None, "zip": round(ratio, 2), "flags": []}
        if has_conf and wt >= LIM["window_min_talk_s"] and un / wt > LIM["unclear_window"]:
            row["flags"].append("unclear")
        if ratio > LIM["zlib_ratio"]:
            row["flags"].append("repetitive")
        if sp > 30 and row["covered"] is not None and row["covered"] < LIM["coverage_warn"]:
            row["flags"].append("speech without text")
        windows.append(row)
    look = [r["window"] for r in windows if r["flags"]]
    if look:
        flag("where to look", "warn", f"{len(look)} of {len(windows)} windows", look)

    verdict = "hold" if any(f["level"] == "hold" for f in flags) else "warn" if flags else "clean"
    res = {"verdict": verdict, "audio_s": round(dur), "speech_s": round(sp_total), "turns": len(turns),
           "coverage": round(cov, 2), "tutor_share": round(share, 2), "unclear_share": round(unclear_s / talk, 2) if has_conf else None,
           "maths_per_hour": round(maths / (dur / 3600)), "flags": flags, "windows": windows, "limits": LIM}
    return res


def main(tf, wav, out, vad_model="silero_vad.onnx"):
    res = check(json.load(open(tf, encoding="utf-8")), wav, vad_model)
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"{tf}: {res['verdict'].upper()} — coverage {res['coverage']:.0%}, tutor {res['tutor_share']:.0%}, "
          f"unclear {res['unclear_share']}, maths {res['maths_per_hour']}/h")
    for f in res["flags"]:
        print(f"  [{f['level']}] {f['check']}: {f['value']}" + (f"  at {', '.join(f['where'])}" if f["where"] else ""))


if __name__ == "__main__":
    main(*sys.argv[1:])
