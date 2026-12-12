"""Name the tutor's diariser label with a voiceprint from the same tutor's other lessons (no heard labels needed).

    python voiceprint.py <emb.onnx> <target.wav> <target diar.json|.rttm> <out prefix> <enrol.wav>=<enrol.rttm> [...]

Enrolment: in each other lesson, the label holding most speaking time is taken as the tutor (an assumption the run
reports on); its turns of 1.5 s or more are embedded (CAM++ ONNX via sherpa-onnx) and averaged into one print.
Target lesson, three namings written as <out prefix>.<name>.json with speakers already named GS / HS:
- most-talk: the label with most time in the target lesson is the tutor (no print; the baseline);
- print-label: the label whose centroid is closest to the print is the tutor;
- print-turn: each turn of 1.5 s or more goes to the nearer of the print and the other label's centroid; shorter
  turns keep their label's naming.
Score them with score_heard.py as NAME=named:<file>. Pupil audio stays on the laptop; the outputs hold times only.
Env: THREADS (8); ENROL_S: use only the longest tutor turns up to this many seconds per enrolment lesson (simulates a
short clip the tutor records once); SAVE_PRINT=<file.npy> saves the print; an enrolment spec ending in .npy loads one;
TURNS=0 skips the turn-by-turn naming.
"""
import collections
import os
import json
import sys
import wave

import numpy as np
import sherpa_onnx

MIN_S = 1.5
MAX_TURNS = 300


def read_wav(p):
    with wave.open(p) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1, p
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


def read_turns(p):
    if p.endswith(".rttm"):
        out = []
        for ln in open(p, encoding="utf-8"):
            f = ln.split()
            if f and f[0] == "SPEAKER":
                out.append((float(f[3]), float(f[3]) + float(f[4]), f[7]))
        return out
    return [(t["start"], t["end"], t["speaker"]) for t in json.load(open(p, encoding="utf-8"))["speakers"]]


class Emb:
    def __init__(self, model):
        self.x = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=model, num_threads=int(os.environ.get("THREADS", 8))))

    def __call__(self, audio, s, e):
        st = self.x.create_stream()
        st.accept_waveform(16000, audio[int(s * 16000):int(e * 16000)])
        st.input_finished()
        v = np.array(self.x.compute(st))
        return v / np.linalg.norm(v)


def unit(v):
    return v / np.linalg.norm(v)


def centroid(emb, audio, turns):
    long = [t for t in turns if t[1] - t[0] >= MIN_S]
    step = max(1, len(long) // MAX_TURNS)
    return unit(np.mean([emb(audio, s, e) for s, e, _ in long[::step]], axis=0))


def talk(turns):
    c = collections.Counter()
    for s, e, k in turns:
        c[k] += e - s
    return c


def main(model, wav, diar, out, *enrol):
    emb = Emb(model)
    prints = []
    for spec in enrol:
        if spec.endswith(".npy"):
            prints.append(np.load(spec))
            print(f"print loaded from {spec}")
            continue
        w, r = spec.split("=")
        turns = read_turns(r)
        c = talk(turns)
        tut = c.most_common(1)[0][0]
        audio = read_wav(w)
        tt = [t for t in turns if t[2] == tut]
        if os.environ.get("ENROL_S"):
            keep, tot = [], 0.0
            for t in sorted(tt, key=lambda t: t[0] - t[1]):
                if tot >= float(os.environ["ENROL_S"]):
                    break
                keep.append(t)
                tot += t[1] - t[0]
            tt = sorted(keep)
            print(f"enrol {w}: {len(tt)} tutor turns, {tot:.0f} s")
        p = centroid(emb, audio, tt)
        others = [t for t in turns if t[2] != tut]  # none when the enrolment is one clip of the tutor alone
        o = centroid(emb, audio, others) if others else None
        print(f"enrol {w}: talk {dict((k, round(v)) for k, v in c.items())}, tutor={tut}"
              + (f", cos(tutor, other)={p @ o:.2f}" if o is not None else ""))
        prints.append(p)
    for i in range(len(prints)):
        for j in range(i + 1, len(prints)):
            print(f"cos(print {i}, print {j}) = {prints[i] @ prints[j]:.2f}")
    tp = unit(np.mean(prints, axis=0))
    if os.environ.get("SAVE_PRINT"):
        np.save(os.environ["SAVE_PRINT"], tp)

    audio = read_wav(wav)
    turns = read_turns(diar)
    c = talk(turns)
    cent = {k: centroid(emb, audio, [t for t in turns if t[2] == k]) for k in c}
    sims = {k: float(v @ tp) for k, v in cent.items()}
    print(f"target talk {dict((k, round(v)) for k, v in c.items())}; cos(label centroid, print) {sims}")
    namings = {"most-talk": c.most_common(1)[0][0], "print-label": max(sims, key=sims.get)}
    for name, tut in namings.items():
        sp = [{"start": s, "end": e, "speaker": "GS" if k == tut else "HS"} for s, e, k in turns]
        json.dump({"tutor_label": tut, "speakers": sp}, open(f"{out}.{name}.json", "w", encoding="utf-8"))
        print(f"{name}: tutor label {tut}")
    if os.environ.get("TURNS") == "0":
        return
    tut = namings["print-label"]
    other = unit(np.mean([v for k, v in cent.items() if k != tut], axis=0))
    sp, moved = [], 0
    for s, e, k in turns:
        r = "GS" if k == tut else "HS"
        if e - s >= MIN_S:
            v = emb(audio, s, e)
            nr = "GS" if v @ tp > v @ other else "HS"
            moved += nr != r
            r = nr
        sp.append({"start": s, "end": e, "speaker": r})
    json.dump({"tutor_label": tut, "speakers": sp}, open(f"{out}.print-turn.json", "w", encoding="utf-8"))
    print(f"print-turn: {moved} of {len(turns)} turns moved off their label")


if __name__ == "__main__":
    main(*sys.argv[1:])
