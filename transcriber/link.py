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

With a sample the tutor is the group it is most like, but only when that likeness means something (`doubt`). Measured
2026-12-17, each of the 3 tutors' samples against all 6 lessons: the tutor's own sample is 0.76-0.94 like the tutor and
0.28-0.45 like the other voice (the two at least 0.35 apart; over any 3 parts of a lesson at least 0.60, and 0.16
apart). Of the 12 pairs with another tutor's sample 8 are refused (under 0.42 for both voices). The other 4 are two
tutors whose voices are alike (0.69 between their samples, up to 0.85 in a lesson): those are taken, and name the right
person. So the check catches noise and a person unlike both voices, not one who sounds like the tutor.

Nor does it catch a clip of somebody who sounds like the pupil: with the voices of the other lessons' pupils as samples, 7
pairs passed (0.51-0.92 like the pupil) and swapped roles the guess had right. In all 7 the voice so named talked 1/3 to
1/15 as long as the other. The tutors' own samples never named a voice that talks less than 1/1.27 of the other (L02). So
a sample that goes against the talking time by more than CLOSE_CALL is followed, and is a close call.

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
SAMPLE_LIKE = 0.5  # a voice less like the sample than this is not the tutor's
SAMPLE_APART = 0.1  # both voices nearly equally like the sample: it does not tell them apart
CLOSE_CALL = 1.5  # without a sample the tutor is sure only when the first voice talks this many times as long as the
# second; with one, only when the other voice does not talk more than this many times as long as the tutor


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


def doubt(near: list[float]) -> str | None:
    """Why a sample this like the voices of the lesson does not say who the tutor is; None when it does. One voice: only
    one was told apart, or has a print."""
    if not near or not max(near) >= SAMPLE_LIKE:
        return "no voice of the lesson is like it"
    if len(near) > 1 and abs(near[0] - near[1]) < SAMPLE_APART:
        return "both voices are about equally like it"
    return None


def name(parts: list[dict], sample: list[float] | None = None
         ) -> tuple[dict[tuple[int, str], str], list[float], bool, str | None]:
    """GS (tutor) or HS (pupil) for every label; the seconds the tutor and the other talk; whether it is a close call;
    why the sample was not trusted (the tutor is then who talks most, and it is a close call)."""
    who, cents, guess = group(parts)
    secs = [0.0, 0.0]
    for (i, label), g in who.items():
        secs[g] += talk(parts[i]["turns"], label)
    near = [_dot(_unit(sample), c) for c in cents if c is not None] if sample is not None else []
    why = doubt(near) if sample is not None else None
    if near and why is None:
        tutor = near.index(max(near))
        close = guess and not secs[1 - tutor] or secs[1 - tutor] > CLOSE_CALL * secs[tutor]
    else:
        tutor = 0 if secs[0] >= secs[1] else 1
        close = guess or why is not None or secs[tutor] < CLOSE_CALL * secs[1 - tutor]
    return {k: "GS" if g == tutor else "HS" for k, g in who.items()}, [secs[tutor], secs[1 - tutor]], close, why
