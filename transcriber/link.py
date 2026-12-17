"""Which label of one 5-minute part is which person in the next, and who of the two is the tutor.

Each part is split into two speakers by itself, so its labels "0" and "1" mean nothing outside it. Every label has a
voice print (chain/part_audio.py). The prints of all parts are put in two groups by likeness (2-means on the unit
sphere, each print weighted by how long it talks). A part where only one person speaks may have both its labels in one
group: the splitter was told to find two.

Measured 2026-12-17 on 6 lessons of 3 tutors (L01, L02, L03, H8, H9, U1) against the whole-lesson run: the same role
for 91-99% of the speaking time, with or without a voice sample once the tutor's group is right. Without a sample the
group that talks most is the tutor; that was wrong in 1 of the 6, for the whole-lesson run as well (L02: 37 and 30
minutes), so two voices that talk about equally long are reported as a close call.

No numpy: a lesson has a few dozen prints, and the tests run without the models' packages.
"""
from __future__ import annotations

import math

SEEDS = 12  # the parts whose two prints differ most start the grouping
CLOSE_CALL = 1.5  # the tutor is sure only when the first voice talks this many times as long as the second


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _unit(v: list[float]) -> list[float]:
    n = math.sqrt(_dot(v, v)) or 1.0
    return [x / n for x in v]


def talk(turns: list[dict], label: str) -> float:
    return sum(t["end"] - t["start"] for t in turns if t["spk"] == label)


def group(parts: list[dict]) -> tuple[dict[tuple[int, str], int], list[list[float] | None]]:
    """{(part number, label): 0 or 1} for every label, and the two groups' prints."""
    keys, prints, weight = [], [], []
    for i, p in enumerate(parts):
        for label, v in sorted(p["voices"].items()):
            keys.append((i, label))
            prints.append(_unit(v))
            weight.append(talk(p["turns"], label))
    pairs = []
    for i in range(len(parts)):
        own = [k for k, key in enumerate(keys) if key[0] == i]
        if len(own) == 2:
            pairs.append((_dot(prints[own[0]], prints[own[1]]), own))
    best: tuple[float, list[int], list[list[float]]] | None = None
    for _, own in sorted(pairs)[:SEEDS]:
        cent = [prints[own[0]], prints[own[1]]]
        who: list[int] = []
        for _ in range(30):
            new = [0 if _dot(v, cent[0]) >= _dot(v, cent[1]) else 1 for v in prints]
            if new == who:
                break
            who = new
            for c in (0, 1):
                mine = [(v, w) for v, w, a in zip(prints, weight, who) if a == c]
                if mine:
                    cent[c] = _unit([sum(v[d] * w for v, w in mine) for d in range(len(prints[0]))])
        score = sum(w * _dot(v, cent[a]) for v, w, a in zip(prints, weight, who))
        if best is None or score > best[0]:
            best = (score, who, cent)
    if best is None:  # never two voices in one part
        who, cents = [0] * len(keys), [prints[0] if prints else None, None]
    else:
        who, cents = best[1], list(best[2])
    out = dict(zip(keys, who))
    for i, p in enumerate(parts):  # labels with only short turns have no print: the other person of that part
        labels = {t["spk"] for t in p["turns"]}
        for label in sorted(labels - set(p["voices"])):
            known = [out[(i, k)] for k in sorted(labels) if (i, k) in out]
            out[(i, label)] = 1 - known[0] if known else 0
    return out, cents


def name(parts: list[dict], sample: list[float] | None = None) -> tuple[dict[tuple[int, str], str], list[float], bool]:
    """GS (tutor) or HS (pupil) for every label; the seconds the tutor and the other talk; whether it is a close call."""
    who, cents = group(parts)
    secs = [0.0, 0.0]
    for (i, label), g in who.items():
        secs[g] += talk(parts[i]["turns"], label)
    if sample is not None:
        s = _unit(sample)
        near = [_dot(s, c) if c is not None else -1.0 for c in cents]
        tutor = 0 if near[0] >= near[1] else 1
        close = False
    else:
        tutor = 0 if secs[0] >= secs[1] else 1
        close = secs[tutor] < CLOSE_CALL * secs[1 - tutor]
    return {k: "GS" if g == tutor else "HS" for k, g in who.items()}, [secs[tutor], secs[1 - tutor]], close
