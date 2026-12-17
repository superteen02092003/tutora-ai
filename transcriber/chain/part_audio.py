"""What a 5-minute part tells besides its words: where there is speech, and one voice print per speaker label.

    python part_audio.py speech <vad.onnx> <wav> <out.json>              {"audio_s", "speech": [[start, end], ...]}
    python part_audio.py voices <emb.onnx> <wav> <labels.json> <out.json>   {"<label>": [192 numbers], ...}

The speech is what qc_transcript.py measures coverage against (the same detector and settings). A label's print is the
mean CAM++ embedding of its turns of 1.5 s or more (voiceprint.py's centroid); a label with none has no print. Prints
are only used to tell which label of one part is which person in the next (link.py); the service keeps them in memory
until the lesson is put together and never sends them out.
"""
import json
import sys


def main(what, model, wav, *rest):
    if what == "speech":
        from qc_transcript import vad
        speech, dur = vad(wav, model)
        res, out = {"audio_s": round(dur, 2), "speech": [[round(s, 2), round(e, 2)] for s, e in speech]}, rest[0]
    else:
        from voiceprint import MIN_S, Emb, centroid, read_turns, read_wav
        emb, audio, turns, out = Emb(model), read_wav(wav), read_turns(rest[0]), rest[1]
        res = {}
        for k in sorted({t[2] for t in turns}):
            own = [t for t in turns if t[2] == k]
            if any(e - s >= MIN_S for s, e, _ in own):
                res[k] = [round(float(x), 5) for x in centroid(emb, audio, own)]
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f)


if __name__ == "__main__":
    main(*sys.argv[1:])
