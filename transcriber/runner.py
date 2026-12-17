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
import wave
from pathlib import Path

import link

HOME = Path(os.environ.get("ASR_HOME", "/models"))  # src/3D-Speaker, gipformer, models/sherpa, silero_vad.onnx
CHAIN = Path(__file__).parent / "chain"
PY = os.environ.get("PYTHON", "python")
THREADS = os.environ.get("THREADS", "4")
EMB = HOME / "models/sherpa/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
VAD = HOME / "silero_vad.onnx"


class ChainError(RuntimeError):
    pass


class PartError(ChainError):
    """The models or the decoder cannot read this part; `audio_s` is its length, when it was decoded."""

    def __init__(self, message: str, audio_s: float | None) -> None:
        super().__init__(message)
        self.audio_s = audio_s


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


PART_S = 300  # the app closes a file every 5 minutes
CUT_SEARCH_S = 10  # a cut made here goes to the quietest moment this close before it


def cut(wav: Path, work: Path) -> list[Path]:
    """A long 16 kHz mono WAV in parts of about 5 minutes, each cut in the quietest 0.2 s of its last 10 seconds, so a
    word is seldom cut in two. Reads a part at a time."""
    work.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    with wave.open(str(wav)) as w:
        rate, left, carry = w.getframerate(), w.getnframes(), b""
        while left or carry:
            want = PART_S * rate - len(carry) // 2
            data = carry + w.readframes(min(want, left))
            left -= min(want, left)
            carry = b""
            if left > 30 * rate:  # a tail of half a minute stays with the part before it
                step = rate // 5
                pcm = memoryview(data).cast("h")
                first = len(pcm) - CUT_SEARCH_S * rate
                at = min(range(first, len(pcm) - step + 1, step), key=lambda i: sum(map(abs, pcm[i:i + step]))) + step // 2
                data, carry = data[:2 * at], data[2 * at:]
            elif left:
                data += w.readframes(left)
                left = 0
            p = work / f"part-{len(out):04d}.wav"
            with wave.open(str(p), "wb") as o:
                o.setnchannels(1)
                o.setsampwidth(2)
                o.setframerate(rate)
                o.writeframes(data)
            out.append(p)
    return out


def run_part(audio: Path, work: Path, speakers: int = 2) -> dict:
    """One 5-minute part by itself: its turns under labels that mean nothing outside it, the print of each label, and
    where there is speech. `finish` puts the parts of a lesson together. A part that cannot be read is a PartError."""
    work.mkdir(parents=True, exist_ok=True)
    known: dict[str, float] = {}
    try:
        return _run_part(audio, work, speakers, known)
    except ChainError as e:
        raise PartError(str(e), known.get("audio_s")) from e


def missing_part(audio_s: float | None) -> dict:
    """In place of a part that could not be read: `finish` keeps its time and says that its words are missing."""
    return {"audio_s": audio_s or float(PART_S), "speech": [], "turns": [], "voices": {}, "sec": 0.0, "missing": True}


def _run_part(audio: Path, work: Path, speakers: int, known: dict[str, float]) -> dict:
    t0 = time.monotonic()
    wav = work / "part.wav"
    _run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(audio), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
          str(wav)], work / "decode.log")
    with wave.open(str(wav)) as w:
        audio_s = known["audio_s"] = w.getnframes() / w.getframerate()
    part: dict = {"audio_s": round(audio_s, 2), "speech": None, "turns": [], "voices": {}}
    if VAD.exists():
        out = work / "speech.json"
        _run([PY, str(CHAIN / "part_audio.py"), "speech", str(VAD), str(wav), str(out)], work / "speech.log")
        part["speech"] = json.loads(out.read_text(encoding="utf-8"))["speech"]
        if sum(e - s for s, e in part["speech"]) < 1:  # a silent part is an empty part, not an error
            return {**part, "sec": round(time.monotonic() - t0, 1)}
    rttm = work / "part.rttm"
    DIAR.run(wav, rttm, speakers)
    spans = read_rttm(rttm) if rttm.exists() else []
    if spans:
        labels, out, voices = work / "labels.json", work / "transcript.json", work / "voices.json"
        labels.write_text(json.dumps({"speakers": [{"start": s, "end": e, "speaker": k} for s, e, k in spans]}),
                          encoding="utf-8")
        _run([PY, str(CHAIN / "transcribe_turns.py"), str(wav), str(labels), str(out)], work / "asr.log",
             GIPFORMER_DIR=str(HOME / "gipformer"))
        _run([PY, str(CHAIN / "part_audio.py"), "voices", str(EMB), str(wav), str(labels), str(voices)],
             work / "voices.log")
        part["turns"] = json.loads(out.read_text(encoding="utf-8"))
        part["voices"] = json.loads(voices.read_text(encoding="utf-8"))
    return {**part, "sec": round(time.monotonic() - t0, 1)}


SAMPLE_SPEECH_S = 10  # a clip of the tutor with less speech than this is not used
SAMPLE_MAX_S = 150  # nor a longer one (the backend takes 120 s): its print is made in one go, and an hour takes 6.8 GB


def sample_print(sample: Path, work: Path) -> list[float]:
    """The voice print of a clip of the tutor alone. A clip that is not audio, too short, too long or silent is a
    ChainError."""
    wav, labels, out = work / "sample.wav", work / "sample.json", work / "sample-voice.json"
    _run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(sample), "-t", str(SAMPLE_MAX_S + 1), "-ac", "1", "-ar", "16000",
          "-c:a", "pcm_s16le", str(wav)], work / "sample.log")  # -t: a long file is never written out whole
    with wave.open(str(wav)) as w:
        dur = heard = w.getnframes() / w.getframerate()
    if dur > SAMPLE_MAX_S:
        raise ChainError(f"the voice sample is longer than {SAMPLE_MAX_S} s")
    if VAD.exists() and dur >= SAMPLE_SPEECH_S:
        speech = work / "sample-speech.json"
        _run([PY, str(CHAIN / "part_audio.py"), "speech", str(VAD), str(wav), str(speech)], work / "sample.log")
        heard = sum(e - s for s, e in json.loads(speech.read_text(encoding="utf-8"))["speech"])
    if heard < SAMPLE_SPEECH_S:
        raise ChainError(f"the voice sample has {heard:.0f} s of speech")
    labels.write_text(json.dumps({"speakers": [{"start": 0.0, "end": dur, "speaker": "tutor"}]}), encoding="utf-8")
    _run([PY, str(CHAIN / "part_audio.py"), "voices", str(EMB), str(wav), str(labels), str(out)], work / "sample.log")
    return json.loads(out.read_text(encoding="utf-8"))["tutor"]


def _mmss(s: float) -> str:
    return f"{int(s // 60):02d}:{int(s % 60):02d}"


def finish(parts: list[dict], work: Path, sample: Path | None = None, sample_lost: str | None = None) -> dict:
    """The parts of one lesson, in order, as one transcript: the same answer as `run`. `sample_lost`: there was a voice
    sample, and why it could not be had. A sample that cannot be used never fails the lesson: the tutor is then who
    talks most, and the flag K12 says so. One that names the voice that talks much less is followed, but `unsure`, with the
    flag K10: it may be somebody else's."""
    work.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    if not any(p["turns"] for p in parts):
        raise ChainError("diarisation found no speech")
    tutor_print = None
    if sample is not None:
        try:
            tutor_print = sample_print(sample, work)
        except Exception:  # noqa: BLE001 - whatever is wrong with the clip, the lesson goes on
            sample_lost = f"it cannot be read, has under {SAMPLE_SPEECH_S} s of speech, or is over {SAMPLE_MAX_S} s long"
    who, secs, close, doubt = link.name(parts, tutor_print)
    sample_lost = sample_lost or doubt
    turns, speech, lost, at = [], [], [], 0.0
    for i, p in enumerate(parts):
        turns += [{**t, "id": len(turns) + n + 1, "start": round(t["start"] + at, 2), "end": round(t["end"] + at, 2),
                   "spk": who[(i, t["spk"])]} for n, t in enumerate(p["turns"])]
        speech += [[s + at, e + at] for s, e in p["speech"] or []]
        if p.get("missing"):
            lost.append(f"{_mmss(at)}–{_mmss(at + p['audio_s'])}")
        at += p["audio_s"]
    qc = None
    if VAD.exists() and all(p["speech"] is not None for p in parts):
        tf, sf, out = work / "transcript.json", work / "speech.json", work / "qc.json"
        tf.write_text(json.dumps(turns, ensure_ascii=False), encoding="utf-8")
        sf.write_text(json.dumps({"audio_s": at, "speech": speech}), encoding="utf-8")
        try:
            _run([PY, str(CHAIN / "qc_transcript.py"), str(tf), str(sf), str(out), str(VAD)], work / "qc.log")
            qc = json.loads(out.read_text(encoding="utf-8"))
        except ChainError as e:  # a failed check does not lose the transcript
            qc = {"verdict": "unchecked", "error": str(e)[:300]}
    flags = []
    if close:
        flags.append({"check": "K10 who is the tutor", "level": "warn", "where": [],
                      "value": f"the two voices talk {secs[0] / 60:.0f} and {secs[1] / 60:.0f} minutes"
                      if secs[1] else "only one voice was told apart"})
    if lost:
        flags.append({"check": "K11 part not transcribed", "level": "warn", "where": lost,
                      "value": f"{len(lost)} of {len(parts)} parts could not be read"})
    if sample_lost:
        flags.append({"check": "K12 voice sample not used", "level": "warn", "where": [], "value": sample_lost})
    if flags:  # said even when the other checks could not run
        qc = qc or {"verdict": "unchecked"}
        qc.setdefault("flags", []).extend(flags)
        qc["verdict"] = "warn" if qc["verdict"] == "clean" else qc["verdict"]
    by_sample = tutor_print is not None and doubt is None
    return {"turns": [{"start": t["start"], "end": t["end"], "speaker": t["spk"], "text": t.get("text", ""),
                       "unclear": bool(t.get("unclear"))} for t in turns],
            "naming": "voice_sample" if by_sample else "most_talk", "unsure": close or not by_sample, "qc": qc,
            "timing_s": {"parts": round(sum(p["sec"] for p in parts)), "finish": round(time.monotonic() - t0)}}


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
