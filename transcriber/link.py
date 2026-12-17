"""Which label of one 5-minute part is which person in the next, and who of the two is the tutor.

Each part is split into two speakers by itself, so its labels "0" and "1" mean nothing outside it. Every label has a
voice print (chain/part_audio.py). The prints of all parts are put in two groups by likeness (2-means on the unit
sphere, each print weighted by how long it talks). A part where only one person speaks may have both its labels in one
group: the splitter was told to find two. With under about 30 s of speech it finds 1 to 4 all the same, so any two
prints of a part can start the groups; when no part has two, the two least alike of the lesson do, if they are unlike
enough, and the answer is a close call.

Measured 2026-12-17 on 6 lessons of 3 tutors (L01, L02, L03, H8, H9, U1) against the whole-lesson run: the same role
for 91-99% of the speaking time, with or without a voice sample once the tutor's group is right. Without a sample the
group that talks most is the tutor; that was wrong in 1 of the 6, for the whole-lesson run as well (L02: 37 and 30
minutes), so two voices that talk about equally long are reported as a close call.

No numpy: a lesson has a few dozen prints, and the tests run without the models' packages.
"""
from __future__ import annotations

import math
from itertools import combinations

SEEDS = 12  # the pairs of prints inside one part that differ most start the grouping
SPLIT_BELOW = 0.6  # no part with two prints: two people only when the least alike prints are less alike than this.
# Measured 2026-12-17 on the 6 lessons, prints of 20 s or more from different parts: one person 0.60-0.98 (5th
# percentile 0.69-0.83), two people 0.22-0.66, and up to 0.90 in L02, whose two voices are alike.
LONG_S = 20  # a print of less talk is too rough for that
CLOSE_CALL = 1.5  # the tutor is sure only when the first voice talks this many times as long as the second


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _unit(v: list[float]) -> list[float]:
    n = math.sqrt(_dot(v, v)) or 1.0
    return [x / n for x in v]


def talk(turns: list[dict], label: str) -> float:
    return sum(t["end"] - t["start"] for t in turns if t["spk"] == label)


def group(parts: list[dict]) -> tuple[dict[tuple[int, str], int], list[list[float] | None], bool]:
    """{(part number, label): 0 or 1} for every label, the two groups' prints, and whether it is a guess: several
    prints, and never two in one part."""
    keys, prints, weight = [], [], []
    for i, p in enumerate(parts):
        for label, v in sorted(p["voices"].items()):
            keys.append((i, label))
            prints.append(_unit(v))
            weight.append(talk(p["turns"], label))
    pairs = []
    for i in range(len(parts)):
        own = [k for k, key in enumerate(keys) if key[0] == i]
        pairs += [(_dot(prints[a], prints[b]), [a, b]) for a, b in combinations(own, 2)]
    guess = not pairs and len(keys) > 1
    if guess:
        long = [k for k in range(len(keys)) if weight[k] >= LONG_S]
        far = min((_dot(prints[a], prints[b]), [a, b])
                  for a, b in combinations(long if len(long) > 1 else range(len(keys)), 2))
        pairs = [far] if far[0] < SPLIT_BELOW else []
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
    if best is None:  # one voice
        who, cents = [0] * len(keys), [prints[0] if prints else None, None]
    else:
        who, cents = best[1], list(best[2])
    out = dict(zip(keys, who))
    for i, p in enumerate(parts):  # labels with only short turns have no print: the other person of that part
        labels = {t["spk"] for t in p["turns"]}
        for label in sorted(labels - set(p["voices"])):
            known = [out[(i, k)] for k in sorted(labels) if (i, k) in out]
            out[(i, label)] = 1 - known[0] if known else 0
    return out, cents, guess


def name(parts: list[dict], sample: list[float] | None = None) -> tuple[dict[tuple[int, str], str], list[float], bool]:
    """GS (tutor) or HS (pupil) for every label; the seconds the tutor and the other talk; whether it is a close call."""
    who, cents, guess = group(parts)
    secs = [0.0, 0.0]
    for (i, label), g in who.items():
        secs[g] += talk(parts[i]["turns"], label)
    if sample is not None:
        s = _unit(sample)
        near = [_dot(s, c) if c is not None else -1.0 for c in cents]
        tutor = 0 if near[0] >= near[1] else 1
        close = guess and not secs[1 - tutor]
    else:
        tutor = 0 if secs[0] >= secs[1] else 1
        close = guess or secs[tutor] < CLOSE_CALL * secs[1 - tutor]
    return {k: "GS" if g == tutor else "HS" for k, g in who.items()}, [secs[tutor], secs[1 - tutor]], close
