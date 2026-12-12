"""3D-Speaker diarisation kept warm: models are loaded once, then one request per line on stdin.

Request (one JSON line):  {"wav": "/path/lesson.wav", "rttm": "/path/lesson.rttm", "speakers": 2}
Answer (one line):        @@RESULT {"ok": true, "turns": 123, "sec": 4.2}   or   @@RESULT {"ok": false, "error": "..."}
Libraries print to stdout too, so only lines starting with @@RESULT are answers.

Same pipeline as `speakerlab/bin/infer_diarization.py` run with --speaker_num N --nprocs 1 on CPU
(the script's own main builds Diarization3Dspeaker the same way); only the start-up is paid once.
"""
import importlib.util
import json
import os
import sys
import time

import torch

HOME = os.environ.get("ASR_HOME", "/models")
torch.set_num_threads(int(os.environ.get("THREADS", "4")))


def load():
    path = os.path.join(HOME, "src/3D-Speaker/speakerlab/bin/infer_diarization.py")
    spec = importlib.util.spec_from_file_location("infer_diarization", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.Diarization3Dspeaker(torch.device("cpu"), False, None, None)


def reply(obj):
    sys.stdout.write("@@RESULT " + json.dumps(obj) + "\n")
    sys.stdout.flush()


def main():
    t = time.monotonic()
    d = load()
    reply({"ok": True, "ready": True, "sec": round(time.monotonic() - t, 1)})
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            t = time.monotonic()
            out = d(req["wav"], speaker_num=req.get("speakers"))
            d.save_diar_output(req["rttm"], os.path.basename(req["wav"]).rsplit(".", 1)[0])
            reply({"ok": True, "turns": len(out), "sec": round(time.monotonic() - t, 1)})
        except Exception as e:  # noqa: BLE001 — the caller decides; the worker stays up
            reply({"ok": False, "error": f"{type(e).__name__}: {str(e)[:400]}"})


if __name__ == "__main__":
    main()
