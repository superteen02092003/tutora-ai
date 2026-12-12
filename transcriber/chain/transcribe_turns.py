"""Transcribe a lesson turn by turn: cut at a diariser's turns, then Gipformer on each turn.

    python transcribe_turns.py <audio> <diar.json> <out.json> [start_s end_s]

Neighbouring turns with the same speaker label and a gap under 0.5 s are joined; turns shorter than 0.3 s are
dropped. Since 2026-12-02 the turns are not decoded one by one: neighbouring turns (gap under PIECE_GAP_S, 2) are
decoded together in pieces of up to PIECE_MAX_S (30) seconds and each token goes back to the turn its timestamp falls
in (twentieth run: word errors 40.0% -> 35.9% on the hand-typed L02 minutes, and faster). PIECE_MAX_S=0 decodes each
turn alone, as before. Output: [{"id", "start", "end", "spk", "text", "lp", "low", "unclear"}] (lp: mean token log-probability; low: share of tokens
below probability 0.5, the confidence qc_transcript.py reads), the input for role labelling by content (luna_roles.py).
Output holds pupils' words: keep it outside the repo. Env: GIPFORMER_DIR, THREADS (8).
"""
import json
import os
import subprocess
import sys

import numpy as np
import sherpa_onnx

SR = 16000
M = os.environ.get("GIPFORMER_DIR", "./gipformer")


def confidence(r):
    """Gipformer's own certainty, per turn: mean token log-probability and the share of tokens under p = 0.5."""
    lp = list(r.ys_log_probs)
    if not lp:
        return {"lp": None, "low": None}
    return {"lp": round(float(np.mean(lp)), 3), "low": round(sum(x < -0.693 for x in lp) / len(lp), 3)}


UNCLEAR_LP = float(os.environ.get("UNCLEAR_LP", -0.20))  # the same limit as K7 in qc_transcript.py (mean_lp)


def _conf(lps):
    """Confidence of a turn, and the unclear mark the gap finder reads: Gipformer's mean token log-probability under
    UNCLEAR_LP, or no words at all. Twenty-seventh run: with turns marked [KHÔNG RÕ] ("unclear") the gap finder keeps
    its confidence and finds what the pupil did right, which the bare machine text lost."""
    if not lps:
        return {"lp": None, "low": None, "unclear": True}
    lp = float(np.mean(lps))
    return {"lp": round(lp, 3), "low": round(sum(x < -0.693 for x in lps) / len(lps), 3), "unclear": lp < UNCLEAR_LP}


def as_text(turns):
    """The transcript as the gap finder reads it: "mm:ss GS|HS: text", unclear turns marked [KHÔNG RÕ]."""
    out = []
    for t in turns:
        mark = "[KHÔNG RÕ] " if t.get("unclear") else ""
        out.append(f"{int(t['start'] // 60):02d}:{int(t['start'] % 60):02d} {t['spk']}: {mark}{t['text'].lower()}")
    return "\n".join(out)


# Maths words Gipformer writes joined (H9HG, 2026-12-04: "CANX" for "căn x" 47 times, "COXY" for "Cô-si"): written
# apart, so the gap finder reads the root and the variable. The words are the same; only the spelling changes.
JOINED = {"CANX": "CĂN X", "CANXI": "CĂN X", "CANXIT": "CĂN X", "COXY": "CÔ SI"}


def unjoin(text):
    return " ".join(JOINED.get(w, w) for w in text.split())


def decode_turns(rec, wave, spans, offset=0.0):
    """Text and confidence for each (start, end) span, times in seconds into wave (minus offset). Spans are decoded
    in joined pieces (PIECE_MAX_S, PIECE_GAP_S) and each token is given back to the span holding its timestamp,
    or the nearest span. Returns [{"text", "lp", "low"}] in the order of spans."""
    max_s = float(os.environ.get("PIECE_MAX_S", 30))
    gap = float(os.environ.get("PIECE_GAP_S", 2))
    if not spans:
        return []
    order = sorted(range(len(spans)), key=lambda i: spans[i][0])
    groups, cur = [], [order[0]]
    for i in order[1:]:
        if max_s and spans[i][0] - spans[cur[-1]][1] < gap and spans[i][1] - spans[cur[0]][0] <= max_s:
            cur.append(i)
        else:
            groups.append(cur)
            cur = [i]
    groups.append(cur)
    snap = float(os.environ.get("SNAP_S", 0))
    toks = {i: [] for i in range(len(spans))}
    emptied = set()
    for g in groups:
        s0, e0 = spans[g[0]][0], max(spans[i][1] for i in g)
        st = rec.create_stream()
        st.accept_waveform(SR, wave[max(0, int((s0 - offset) * SR)):int((e0 - offset) * SR)])
        rec.decode_stream(st)
        r = st.result
        # Whole words (a token starting with a space, which sherpa writes for ▁, opens one), so a word is never split
        # between two turns.
        words = []
        for tok, ts, lp in zip(r.tokens, r.timestamps, r.ys_log_probs):
            at = s0 + ts
            if not words or tok.startswith((" ", "▁")):
                words.append({"t0": at, "t1": at, "toks": []})
            words[-1]["t1"] = at
            words[-1]["toks"].append((tok, lp))

        def home(at):
            return min(g, key=lambda i: 0 if spans[i][0] <= at < spans[i][1]
                       else min(abs(at - spans[i][0]), abs(at - spans[i][1])))
        owner = [home(w["t0"]) for w in words]
        if snap:
            # The speaker split puts a change of speaker up to a second late, so the next speaker's first word lands
            # in the turn before ("p nhá câu ba này" with "p" given to the pupil, Khanh, 2026-12-03). Move each
            # boundary to the widest pause between words within SNAP_S of it.
            had = {i for i in g if i in owner}
            for a, b in zip(g, g[1:]):
                idx = [k for k, o in enumerate(owner) if o in (a, b)]
                if not idx:
                    continue
                ws = [words[k] for k in idx]
                bound = (spans[a][1] + spans[b][0]) / 2
                c0 = sum(owner[k] == a for k in idx)
                best, best_gap = c0, None
                reach = int(os.environ.get("SNAP_WORDS", 99))  # how many words a boundary may move
                for c in range(max(0, c0 - reach), min(len(ws), c0 + reach) + 1):
                    left = ws[c - 1]["t1"] if c else spans[a][0]
                    right = ws[c]["t0"] if c < len(ws) else spans[b][1]
                    if abs((left + right) / 2 - bound) > snap:
                        continue
                    gp = right - left
                    if best_gap is None or gp > best_gap + 1e-6 or (abs(gp - best_gap) <= 1e-6 and abs(c - c0) < abs(best - c0)):
                        best, best_gap = c, gp
                for n, k in enumerate(idx):
                    owner[k] = a if n < best else b
            emptied |= {i for i in had if i not in owner}
        for w, o in zip(words, owner):
            toks[o] += w["toks"]
    for i in range(len(spans)):
        # A short turn whose words landed in a neighbour of the same piece (a pupil's "mười hai" after the tutor's
        # question, 2026-12-02) is decoded on its own, so its speaker keeps the words; same word errors on L02.
        # A turn emptied by moving a boundary to a pause stays empty: its sound was the neighbour's word.
        if not toks[i] and max_s and i not in emptied:
            st = rec.create_stream()
            st.accept_waveform(SR, wave[max(0, int((spans[i][0] - offset) * SR)):int((spans[i][1] - offset) * SR)])
            rec.decode_stream(st)
            toks[i] = list(zip(st.result.tokens, st.result.ys_log_probs))
    return [{"text": unjoin("".join(k for k, _ in toks[i]).replace("▁", " ").strip()), **_conf([lp for _, lp in toks[i]]),
             **({"moved": True} if i in emptied and not toks[i] else {})} for i in range(len(spans))]


def main(audio, diar, out, w0=0, w1=1e9):
    w0, w1 = float(w0), float(w1)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", audio, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    wave = np.frombuffer(raw, dtype=np.float32)
    turns = sorted((s["start"], s["end"], s["speaker"]) for s in json.load(open(diar, encoding="utf-8"))["speakers"])
    joined = []
    for s, e, k in turns:
        if e < w0 or s > w1:
            continue
        if joined and joined[-1][2] == k and s - joined[-1][1] < 0.5:
            joined[-1] = (joined[-1][0], max(e, joined[-1][1]), k)
        else:
            joined.append((s, e, k))
    rec = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=os.path.join(M, "encoder.onnx"), decoder=os.path.join(M, "decoder.onnx"),
        joiner=os.path.join(M, "joiner.onnx"), tokens=os.path.join(M, "tokens.txt"),
        num_threads=int(os.environ.get("THREADS", 8)), sample_rate=SR, feature_dim=80, decoding_method="greedy_search")
    keep = [(s, e, k) for s, e, k in joined if e - s >= 0.3]
    res = [{"id": i + 1, "start": round(s, 2), "end": round(e, 2), "spk": k, **d}
           for i, ((s, e, k), d) in enumerate(zip(keep, decode_turns(rec, wave, [(s, e) for s, e, _ in keep])))]
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=0)
    print(f"{len(res)} turns written to {out} ({sum(1 for r in res if r['text'].strip())} with text)")


if __name__ == "__main__":
    main(*sys.argv[1:])
