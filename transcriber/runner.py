"""One lesson through the decided chain (decision 2026-11-28; tested 2026-12-12 on Vietnix Linux 4).

decode (ffmpeg, 16 kHz mono) -> 3D-Speaker CAM++ diarisation (2 speakers) -> name the tutor
(voice sample if given, else the label that talks most) -> Gipformer turn by turn -> quality check.

Each step is a subprocess, so a crash or a memory spike in one lesson never takes the service down.
Everything is written in `work`, which the caller deletes after the job.
"""
from __future__ import annotations

import collections
import json
import os
import subprocess
import threading
import time
from pathlib import Path

HOME = Path(os.environ.get("ASR_HOME", "/models"))  # src/3D-Speaker, gipformer, models/sherpa, silero_vad.onnx
CHAIN = Path(__file__).parent / "chain"
PY = os.environ.get("PYTHON", "python")
THREADS = os.environ.get("THREADS", "4")
EMB = HOME / "models/sherpa/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
VAD = HOME / "silero_vad.onnx"


class ChainError(RuntimeError):
    pass


class WarmDiarizer:
    """One long-lived `chain/diar_worker.py` process holding 3D-Speaker's models (about 40 s of start-up saved
    per job, measured 2026-12-12). Started on first use or by `start()`; restarted if it dies; a lock keeps one
    request at a time. Set WARM_DIARISER=0 to fall back to one subprocess per job."""

    def __init__(self) -> None:
        self.p: subprocess.Popen | None = None
        self.lock = threading.Lock()

    def _spawn(self) -> None:
        e = {**os.environ, "THREADS": THREADS, "OMP_NUM_THREADS": THREADS, "MKL_NUM_THREADS": THREADS,
             "PYTHONPATH": str(HOME / "src/3D-Speaker"), "ASR_HOME": str(HOME)}
        self.p = subprocess.Popen([PY, str(CHAIN / "diar_worker.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, bufsize=1, env=e)
        self._read()  # the "ready" line

    def _read(self) -> dict:
        assert self.p and self.p.stdout
        for line in self.p.stdout:
            if line.startswith("@@RESULT "):
                return json.loads(line[9:])
        raise ChainError("diarisation worker stopped")

    def start(self) -> None:
        with self.lock:
            if self.p is None or self.p.poll() is not None:
                self._spawn()

    def run(self, wav: Path, rttm: Path, speakers: int) -> dict:
        with self.lock:
            for attempt in (1, 2):
                if self.p is None or self.p.poll() is not None:
                    self._spawn()
                try:
                    assert self.p and self.p.stdin
                    self.p.stdin.write(json.dumps({"wav": str(wav), "rttm": str(rttm), "speakers": speakers}) + "\n")
                    self.p.stdin.flush()
                    r = self._read()
                except (BrokenPipeError, ChainError):
                    self.p = None
                    if attempt == 2:
                        raise ChainError("diarisation worker died twice")
                    continue
                if not r.get("ok"):
                    raise ChainError(f"diarisation: {r.get('error')}")
                return r
        raise ChainError("unreachable")


DIAR = WarmDiarizer()


def _run(cmd: list[str], log: Path, **env: str) -> None:
    e = {**os.environ, "THREADS": THREADS, "OMP_NUM_THREADS": THREADS, "MKL_NUM_THREADS": THREADS,
         "PYTHONPATH": str(HOME / "src/3D-Speaker"), **env}
    with open(log, "w", encoding="utf-8") as f:
        r = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=e)
    if r.returncode != 0:
        tail = log.read_text(encoding="utf-8", errors="replace")[-600:]
        raise ChainError(f"{cmd[1] if len(cmd) > 1 else cmd[0]} exited {r.returncode}: {tail}")


def read_rttm(p: Path) -> list[tuple[float, float, str]]:
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        f = ln.split()
        if f and f[0] == "SPEAKER":
            out.append((float(f[3]), float(f[3]) + float(f[4]), f[7]))
    return out


def most_talk(turns: list[tuple[float, float, str]]) -> dict:
    """Without a voice sample: the label with most speaking time is the tutor (the run is marked unsure)."""
    c: collections.Counter = collections.Counter()
    for s, e, k in turns:
        c[k] += e - s
    tut = c.most_common(1)[0][0] if c else None
    return {"tutor_label": tut,
            "speakers": [{"start": s, "end": e, "speaker": "GS" if k == tut else "HS"} for s, e, k in turns]}


def join(files: list[Path], work: Path) -> Path:
    """One lesson's files, in order, as one 16 kHz mono WAV. Each is decoded by itself first, so a file with another
    codec, rate or channel count (an imported recording) joins like the rest; the WAVs are then appended. The decoded
    files are removed as soon as they are joined: an hour is 115 MB."""
    work.mkdir(parents=True, exist_ok=True)
    wavs = []
    for i, f in enumerate(files):
        wav = work / f"{i:04d}.wav"
        _run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(f), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
              str(wav)], work / "join.log")
        wavs.append(wav)
    (work / "list.txt").write_text("".join(f"file '{w.name}'\n" for w in wavs), encoding="utf-8")
    out = work / "lesson-joined.wav"
    _run(["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(work / "list.txt"),
          "-c", "copy", str(out)], work / "join.log")
    for w in wavs:
        w.unlink()
    return out


def run(audio: Path, work: Path, sample: Path | None = None, speakers: int = 2) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    timing: dict[str, int] = {}
    t_all = time.monotonic()

    def step(name: str, fn) -> None:
        t = time.monotonic()
        fn()
        timing[name] = round(time.monotonic() - t)

    wav = work / "lesson.wav"
    step("decode", lambda: _run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(audio), "-ac", "1", "-ar", "16000",
                                 str(wav)], work / "decode.log"))
    rttm = work / "lesson.rttm"
    if os.environ.get("WARM_DIARISER", "1") == "1":
        step("diarise", lambda: DIAR.run(wav, rttm, speakers))
    else:
        step("diarise", lambda: _run([PY, str(HOME / "src/3D-Speaker/speakerlab/bin/infer_diarization.py"),
                                      "--wav", str(wav), "--out_dir", str(work), "--speaker_num", str(speakers),
                                      "--nprocs", "1", "--diable_progress_bar"], work / "diar.log"))
    if not rttm.exists() or not read_rttm(rttm):
        raise ChainError("diarisation found no speech")

    labels = work / "labels.json"
    naming = "most_talk"
    if sample is not None:
        def name() -> None:
            swav = work / "sample.wav"
            _run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(sample), "-ac", "1", "-ar", "16000", str(swav)],
                 work / "sample.log")
            dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                        "csv=p=0", str(swav)], capture_output=True, text=True).stdout or 0)
            # The sample is the tutor alone: one turn over the whole clip.
            (work / "sample.rttm").write_text(f"SPEAKER sample 1 0.000 {dur:.3f} <NA> <NA> tutor <NA> <NA>\n")
            _run([PY, str(CHAIN / "voiceprint.py"), str(EMB), str(wav), str(rttm), str(work / "named"),
                  f"{swav}={work / 'sample.rttm'}"], work / "name.log", TURNS="0")
            (work / "named.print-label.json").replace(labels)
        step("name", name)
        naming = "voice_sample"
    else:
        step("name", lambda: labels.write_text(json.dumps(most_talk(read_rttm(rttm))), encoding="utf-8"))

    out = work / "transcript.json"
    step("transcribe", lambda: _run([PY, str(CHAIN / "transcribe_turns.py"), str(audio), str(labels), str(out)],
                                    work / "asr.log", GIPFORMER_DIR=str(HOME / "gipformer")))
    qc_out = work / "qc.json"
    qc = None
    if VAD.exists():
        try:
            step("check", lambda: _run([PY, str(CHAIN / "qc_transcript.py"), str(out), str(wav), str(qc_out), str(VAD)],
                                       work / "qc.log"))
            qc = json.loads(qc_out.read_text(encoding="utf-8"))
        except ChainError as e:  # a failed check does not lose the transcript
            qc = {"verdict": "unchecked", "error": str(e)[:300]}

    raw = json.loads(out.read_text(encoding="utf-8"))
    turns = [{"start": t["start"], "end": t["end"], "speaker": t["spk"], "text": t.get("text", ""),
              "unclear": bool(t.get("unclear"))} for t in raw]
    timing["total"] = round(time.monotonic() - t_all)
    return {"turns": turns, "naming": naming, "unsure": naming == "most_talk", "qc": qc, "timing_s": timing}
