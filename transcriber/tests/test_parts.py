"""Part by part: sessions fed while a lesson is recorded, the job that puts it together, and who is who across parts."""
import array
import inspect
import math
import random
import sys
import time
import types
import wave

import httpx
import pytest
from fastapi.testclient import TestClient
from test_service import H, URLS, client, wait  # noqa: F401 (client is a fixture)

import link
import runner
import service

SID = "ab" * 16


def voice(kind, noise=0.35, seed=0):
    """A made-up print near one of two people."""
    r = random.Random(f"{kind}-{seed}")
    base = random.Random(kind)
    return link._unit([base.gauss(0, 1) + noise * r.gauss(0, 1) for _ in range(64)])


def part(seed, **secs):
    """A part where label "0" / "1" talks; secs is label="person:seconds"."""
    turns, voices, at = [], {}, 0.0
    for label, spec in secs.items():
        who, s = spec.split(":")
        turns.append({"start": at, "end": at + float(s), "spk": label[1:], "text": who, "unclear": False})
        voices[label[1:]] = voice(who, seed=seed)
        at += float(s)
    return {"audio_s": 300.0, "speech": [[0.0, at]], "turns": turns, "voices": voices, "sec": 1.0}


# ── who is who ──


def roles(parts, **kw):
    who, secs, close, _ = link.name(parts, **kw)
    return [{p["turns"][n]["text"]: who[(i, t["spk"])] for n, t in enumerate(p["turns"])} for i, p in enumerate(parts)], close


def test_labels_that_swap_between_parts_are_put_right():
    parts = [part(i, **({"_0": "T:150", "_1": "P:40"} if i % 2 else {"_0": "P:40", "_1": "T:150"})) for i in range(12)]
    who, close = roles(parts)
    assert all(r == {"T": "GS", "P": "HS"} for r in who) and not close


def test_a_part_where_the_pupil_talks_most_and_one_with_one_voice():
    parts = [part(i, _0="T:150", _1="P:40") for i in range(6)]
    parts.append(part(90, _0="P:200", _1="T:20"))  # the whole lesson decides, not the part
    alone = part(91, _0="T:100", _1="T:80")  # the splitter was told to find two
    alone["voices"]["1"] = voice("T", seed=92)
    parts.append(alone)
    who = link.name(parts)[0]
    assert who[(6, "0")] == "HS" and who[(6, "1")] == "GS" and who[(7, "0")] == who[(7, "1")] == "GS"


def test_a_label_without_a_print_is_the_other_person():
    parts = [part(i, _0="T:150", _1="P:40") for i in range(3)]
    del parts[1]["voices"]["1"]
    assert link.name(parts)[0][(1, "1")] == "HS"


def test_two_voices_that_talk_alike_are_a_close_call_and_a_sample_settles_it():
    parts = [part(i, _0="P:120", _1="T:100") for i in range(5)]
    who, close = roles(parts)
    assert close and who[0] == {"P": "GS", "T": "HS"}  # wrong, and said to be unsure
    who, close = roles(parts, sample=voice("T", seed=77))
    assert not close and who[0] == {"P": "HS", "T": "GS"}


def test_a_sample_that_names_the_voice_that_talks_much_less_is_a_close_call():
    """A clip of somebody who sounds like the pupil passes `doubt`; a real tutor who talks that little is marked too."""
    for pupil, flagged in ((127, False), (149, False), (151, True), (900, True)):
        parts = [part(i, _0=f"P:{pupil}", _1="T:100") for i in range(5)]
        who, secs, close, why = link.name(parts, sample=voice("T", seed=77))
        assert who[(0, "1")] == "GS" and secs == [500, 5 * pupil] and why is None and close is flagged


def test_one_part_and_one_voice():
    assert link.name([part(0, _0="T:100")])[0] == {(0, "0"): "GS"}


def test_three_labels_in_one_part_still_give_two_people():
    """Under about 30 s of speech 3D-Speaker ignores "two speakers"."""
    one = part(0, _0="T:150", _1="P:60", _2="T:8")
    one["voices"]["2"] = voice("T", seed=5)
    who, _, close, _ = link.name([one])
    assert who == {(0, "0"): "GS", (0, "1"): "HS", (0, "2"): "GS"} and not close


def test_one_voice_in_every_part_is_split_only_when_unlike_and_is_a_close_call():
    two = [part(i, _0="T:60") for i in range(6)] + [part(9, _0="P:40")]
    who, secs, close, _ = link.name(two)
    assert [who[(i, "0")] for i in range(7)] == ["GS"] * 6 + ["HS"] and secs == [360, 40] and close
    who, secs, close, _ = link.name([part(i, _0="T:60") for i in range(6)])
    assert set(who.values()) == {"GS"} and secs == [360, 0] and close  # nobody else was heard: said, not hidden
    assert link.name(two, sample=voice("P", seed=77))[0][(6, "0")] == "GS"


@pytest.mark.parametrize(("near", "trusted"), [
    ([0.76, 0.40], True), ([0.45, 0.84], True), ([0.50, 0.39], True), ([0.51], True), ([0.75, 0.64], True),
    ([0.49, 0.28], False), ([0.31, 0.36], False), ([0.49], False), ([0.75, 0.66], False), ([], False),
    ([math.nan, math.nan], False),
])
def test_when_a_sample_says_who_the_tutor_is(near, trusted):
    """The measured numbers of the docstring of link.py, and the limits themselves."""
    assert (link.doubt(near) is None) is trusted


def test_a_sample_of_nobody_in_the_lesson_is_not_trusted():
    parts = [part(i, _0="T:150", _1="P:40") for i in range(6)]
    who, secs, close, why = link.name(parts, sample=voice("somebody else"))
    assert who[(0, "0")] == "GS" and secs == [900, 240] and close and why == "no voice of the lesson is like it"
    middle = link._unit([a + b for a, b in zip(voice("T", seed=0), voice("P", seed=0))])
    assert link.name(parts, sample=middle)[2:] == (True, "both voices are about equally like it")
    for p in parts:
        p["voices"] = {}  # only short turns
    assert link.name(parts, sample=voice("T"))[3] is not None


# ── the parts put together ──


def test_audio_without_speech_for_the_diariser_is_an_empty_part(tmp_path, monkeypatch):
    """The answer of chain/diar_worker.py when only Silero hears something: ok, an empty rttm."""
    vad = tmp_path / "vad.onnx"
    vad.write_bytes(b"x")
    monkeypatch.setattr(runner, "VAD", vad)

    def fake_run(cmd, log, **env):
        if cmd[0] == "ffmpeg":
            with wave.open(cmd[-1], "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000), w.writeframes(bytes(2 * 16000 * 8))
        else:
            assert cmd[2] == "speech"  # no transcribing
            open(cmd[-1], "w").write('{"audio_s": 8.0, "speech": [[1.0, 4.97]]}')

    monkeypatch.setattr(runner, "_run", fake_run)
    monkeypatch.setattr(runner.DIAR, "run", lambda wav, rttm, speakers: rttm.write_text("") or {"ok": True, "turns": 0})
    p = runner.run_part(tmp_path / "a", tmp_path / "w")
    assert p["turns"] == [] and p["voices"] == {} and p["audio_s"] == 8.0 and p["speech"] == [[1.0, 4.97]]
    with pytest.raises(runner.ChainError, match="no speech"):  # a whole lesson of it: failed, as before
        runner.run(tmp_path / "a", tmp_path / "w2")

    def boom(*a):
        raise runner.ChainError("diarisation: x")
    monkeypatch.setattr(runner.DIAR, "run", boom)
    with pytest.raises(runner.PartError) as e:
        runner.run_part(tmp_path / "a", tmp_path / "w3")
    assert e.value.audio_s == 8.0


def test_the_diariser_answers_zero_turns_when_it_hears_nobody(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(set_num_threads=lambda n: None))
    monkeypatch.syspath_prepend(str(runner.CHAIN))
    import diar_worker

    class Pipeline:
        chunks = []

        def __call__(self, wav, speaker_num=None):
            self.do_emb_extraction(self.chunks, wav)
            return [[0.0, 1.0, 0]]

        def do_emb_extraction(self, chunks, wav):
            return max(chunks)

        def save_diar_output(self, rttm, name):
            open(rttm, "w").write(name)

    d, rttm = diar_worker.no_speech_is_told(Pipeline()), tmp_path / "a.rttm"
    req = {"wav": str(tmp_path / "a.wav"), "rttm": str(rttm), "speakers": 2}
    assert diar_worker.answer(d, req) == 0 and rttm.read_text() == ""
    d.chunks = [[0.0, 1.0]]
    assert diar_worker.answer(d, req) == 1 and rttm.read_text() == "a"


def test_finish_names_the_minutes_of_a_part_that_could_not_be_read(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "VAD", tmp_path / "none")
    res = runner.finish([part(1, _0="T:60", _1="P:20"), runner.missing_part(None), part(2, _0="T:60", _1="P:20")],
                        tmp_path / "w")
    assert res["turns"][2]["start"] == 600
    assert res["qc"] == {"verdict": "unchecked", "flags": [
        {"check": "K11 part not transcribed", "level": "warn", "where": ["05:00–10:00"],
         "value": "1 of 3 parts could not be read"}]}


def test_finish_shifts_times_and_warns_on_a_close_call(tmp_path, monkeypatch):
    vad = tmp_path / "vad.onnx"
    vad.write_bytes(b"x")
    monkeypatch.setattr(runner, "VAD", vad)
    seen = {}

    def fake_run(cmd, log, **env):
        assert "qc_transcript.py" in cmd[1]
        seen["turns"] = runner.json.loads(open(cmd[2], encoding="utf-8").read())
        seen["speech"] = runner.json.loads(open(cmd[3], encoding="utf-8").read())
        open(cmd[4], "w", encoding="utf-8").write('{"verdict": "clean", "flags": []}')

    monkeypatch.setattr(runner, "_run", fake_run)
    silent = {"audio_s": 300.0, "speech": [], "turns": [], "voices": {}, "sec": 0.5}
    res = runner.finish([part(1, _0="T:60", _1="P:50"), silent, part(2, _0="P:50", _1="T:60")], tmp_path / "w")
    assert [(t["start"], t["end"], t["speaker"]) for t in res["turns"]] == [
        (0, 60, "GS"), (60, 110, "HS"), (600, 650, "HS"), (650, 710, "GS")]
    assert [t["id"] for t in seen["turns"]] == [1, 2, 3, 4]
    assert seen["speech"] == {"audio_s": 900.0, "speech": [[0.0, 110.0], [600.0, 710.0]]}
    assert res["qc"]["verdict"] == "warn" and res["qc"]["flags"][0]["check"].startswith("K10")
    assert res["naming"] == "most_talk" and res["unsure"] is True
    with pytest.raises(runner.ChainError):
        runner.finish([silent, silent], tmp_path / "w2")


@pytest.fixture
def told(tmp_path, monkeypatch):
    """`finish` with the checks answering clean, and the clip's speech and print as the test sets them."""
    vad = tmp_path / "vad.onnx"
    vad.write_bytes(b"x")
    monkeypatch.setattr(runner, "VAD", vad)
    clip = types.SimpleNamespace(seconds=40, speech=35.0, voice=voice("T", seed=77), error=None)

    def fake_run(cmd, log, **env):
        if cmd[0] == "ffmpeg":
            if clip.error:
                raise runner.ChainError(clip.error)
            with wave.open(cmd[-1], "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000), w.writeframes(bytes(32000 * clip.seconds))
        elif "qc_transcript.py" in cmd[1]:
            open(cmd[4], "w", encoding="utf-8").write('{"verdict": "clean", "flags": []}')
        elif cmd[2] == "speech":
            open(cmd[-1], "w").write(runner.json.dumps({"audio_s": clip.seconds, "speech": [[1.0, 1.0 + clip.speech]]}))
        else:
            assert cmd[2] == "voices"
            open(cmd[-1], "w").write(runner.json.dumps({"tutor": clip.voice}))

    monkeypatch.setattr(runner, "_run", fake_run)
    # the pupil talks most: without a usable sample the roles are swapped
    clip.parts = [part(i, _0="P:150", _1="T:60") for i in range(4)]
    clip.finish = lambda **kw: runner.finish(clip.parts, tmp_path / "w", **kw)
    clip.file = tmp_path / "clip"
    return clip


def test_the_sample_names_the_tutor(told):
    told.parts = [part(i, _0="P:120", _1="T:100") for i in range(4)]
    res = told.finish(sample=told.file)
    assert [t["speaker"] for t in res["turns"][:2]] == ["HS", "GS"]
    assert res["naming"] == "voice_sample" and res["unsure"] is False and res["qc"] == {"verdict": "clean", "flags": []}


def test_a_sample_that_goes_against_the_talking_time_is_followed_but_unsure(told):
    res = told.finish(sample=told.file)
    assert [t["speaker"] for t in res["turns"][:2]] == ["HS", "GS"] and res["naming"] == "voice_sample"
    assert res["unsure"] is True and res["qc"]["verdict"] == "warn"
    assert [f["check"] for f in res["qc"]["flags"]] == ["K10 who is the tutor"]


def test_a_long_clip_is_never_decoded_whole(told, tmp_path, monkeypatch):
    """The print of an hour takes 6.8 GB; the length the app says is not proof."""
    seen, run = [], runner._run
    monkeypatch.setattr(runner, "_run", lambda cmd, log, **env: (seen.append(cmd), run(cmd, log, **env)))
    told.seconds, told.speech = runner.SAMPLE_MAX_S + 1, 100.0
    with pytest.raises(runner.ChainError, match="longer than 150 s"):
        runner.sample_print(told.file, tmp_path)
    assert len(seen) == 1 and seen[0][seen[0].index("-t") + 1] == str(runner.SAMPLE_MAX_S + 1)  # no model was started
    told.seconds = runner.SAMPLE_MAX_S
    assert runner.sample_print(told.file, tmp_path) == told.voice


@pytest.mark.parametrize(("change", "says"), [
    ({"error": "ffmpeg exited 1"}, "cannot be read"), ({"seconds": 4}, "under 10 s"), ({"speech": 2.0}, "under 10 s"),
    ({"seconds": 151}, "over 150 s"),
])
def test_a_sample_that_cannot_be_used_does_not_fail_the_lesson(told, change, says):
    vars(told).update(change)
    res = told.finish(sample=told.file)
    assert res["naming"] == "most_talk" and res["unsure"] is True and res["turns"][0]["speaker"] == "GS"
    assert res["qc"]["verdict"] == "warn"
    assert [(f["check"], f["level"], says in f["value"]) for f in res["qc"]["flags"]] == [
        ("K12 voice sample not used", "warn", True)]


def test_a_sample_like_neither_voice_is_not_used_and_the_tutor_is_a_close_call(told):
    told.voice = voice("somebody else")
    res = told.finish(sample=told.file)
    assert res["naming"] == "most_talk" and res["unsure"] is True and res["qc"]["verdict"] == "warn"
    assert [f["check"][:3] for f in res["qc"]["flags"]] == ["K10", "K12"]


def test_a_sample_that_could_not_be_fetched_is_said_also_without_the_other_checks(told, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "VAD", tmp_path / "none")
    res = told.finish(sample_lost="it could not be fetched")
    assert res["naming"] == "most_talk" and res["qc"] == {"verdict": "unchecked", "flags": [
        {"check": "K12 voice sample not used", "level": "warn", "where": [], "value": "it could not be fetched"}]}


def test_cut_goes_to_the_quiet_moment_and_loses_nothing(tmp_path, monkeypatch):
    rate = 16000
    monkeypatch.setattr(runner, "PART_S", 60)
    n = rate * 150
    pcm = array.array("h", (int(8000 * math.sin(i / 7)) for i in range(n)))
    for i in range(rate * 54, rate * 54 + rate // 2):  # half a second of quiet at 0:54
        pcm[i] = 0
    src = tmp_path / "a.wav"
    with wave.open(str(src), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate), w.writeframes(pcm.tobytes())
    parts = runner.cut(src, tmp_path / "p")
    data = []
    for p in parts:
        with wave.open(str(p)) as w:
            data.append(w.readframes(w.getnframes()))
    assert b"".join(data) == pcm.tobytes()
    assert 54 <= len(data[0]) / 2 / rate <= 54.5
    assert all(30 <= len(d) / 2 / rate <= 91 for d in data)


# ── the service ──


@pytest.fixture
def chain(client, monkeypatch):  # noqa: F811
    """run_part and finish replaced; `made` lists the links worked on, in order."""
    c = client
    c.made, c.fail, c.hold, c.unreadable = [], {}, False, set()
    c.fetched, c.sample_errors = [], []

    async def fetch(url, dest, limit):
        c.fetched.append((url, limit))
        if "voice" in url and c.sample_errors:
            dest.write_text("half")
            raise c.sample_errors.pop(0)
        dest.write_text(url.split("?")[0].rsplit("/", 1)[1])

    def run_part(audio, work, speakers=2):
        n = audio.read_text()
        while c.hold:
            time.sleep(0.01)
        c.made.append(n)
        if n in c.unreadable:
            raise runner.PartError("bad audio", 290.0)
        if c.fail.get(n, 0):
            c.fail[n] -= 1
            raise runner.ChainError("bad part")
        return {"audio_s": 300.0, "speech": [], "turns": [n], "voices": {}, "sec": 1.0}

    def finish(parts, work, sample=None, sample_lost=None):
        c.parts = parts
        c.sample = (sample and sample.read_text(), sample_lost)
        return {"turns": [p["turns"][0] for p in parts if p["turns"]], "naming": "most_talk", "unsure": True, "qc": None,
                "timing_s": {"parts": len(parts), "finish": 0}}

    monkeypatch.setattr(service, "fetch", fetch)
    monkeypatch.setattr(service, "RETRY_WAIT_S", 0)
    monkeypatch.setattr(runner, "run_part", run_part)
    monkeypatch.setattr(runner, "finish", finish)
    return c


def put(c, *names, sid=SID):
    body = {"parts": [{"key": f"{n}:1", "audio_url": f"https://example.test/{n}?X-Amz-Signature=s{n}"} for n in names]}
    r = c.put(f"/sessions/{sid}/parts", json=body, headers=H)
    assert r.status_code == 202
    return r.json()["parts"]


def finish_lesson(c, *names, sid=SID):
    body = {"lesson_id": "L1", "by_part": True, "session": sid, "part_keys": [f"{n}:1" for n in names],
            "audio_urls": [f"https://example.test/{n}?X-Amz-Signature=s{n}" for n in names]}
    r = c.post("/jobs", json=body, headers=H)
    assert r.status_code == 202, r.text
    return wait(c, r.json()["job_id"]), r.json()["job_id"]


def until(test):
    for _ in range(200):
        if test():
            return
        time.sleep(0.02)
    raise AssertionError("never")


def test_parts_are_made_while_recording_and_only_once(chain):
    put(chain, "a", "b")
    until(lambda: chain.made == ["a", "b"])
    assert put(chain, "a", "b", "c") == {"a:1": "done", "b:1": "done", "c:1": "queued"}
    until(lambda: chain.made == ["a", "b", "c"])
    res, jid = finish_lesson(chain, "a", "b", "c", "d")
    assert res["status"] == "done" and res["turns"] == ["a", "b", "c", "d"]
    assert chain.made == ["a", "b", "c", "d"]  # only the last part was left to do
    assert service.sessions == {} and "Signature" not in str(service.jobs[jid])
    assert not list(service.WORK.iterdir())


def test_after_a_restart_everything_is_made_from_the_links(chain):
    res, _ = finish_lesson(chain, "a", "b")
    assert res["status"] == "done" and res["turns"] == ["a", "b"] and chain.made == ["a", "b"]


def test_a_part_with_another_size_is_not_taken_from_the_session(chain):
    put(chain, "a")
    until(lambda: chain.made == ["a"])
    body = {"lesson_id": "L1", "by_part": True, "session": SID, "part_keys": ["a:2"],
            "audio_urls": ["https://example.test/a2"]}
    r = chain.post("/jobs", json=body, headers=H)
    assert wait(chain, r.json()["job_id"])["turns"] == ["a2"]


def test_a_failed_part_is_tried_again_then_fails_the_job(chain):
    chain.fail = {"b": 1}
    put(chain, "a", "b")
    until(lambda: chain.made == ["a", "b"])
    assert finish_lesson(chain, "a", "b")[0]["status"] == "done"
    chain.fail = {"c": 9}
    res, _ = finish_lesson(chain, "a", "c", sid="cd" * 16)
    assert res["status"] == "failed" and "bad part" in res["error"]


def test_a_failed_live_part_is_tried_three_times_at_most(chain):
    chain.fail = {"a": 99}
    for _ in range(6):
        put(chain, "a")
        until(lambda: service.sessions[SID]["parts"]["a:1"].status == "failed")
    assert chain.made == ["a"] * 3


def test_a_finished_lesson_goes_before_lessons_still_running(chain):
    chain.hold = True
    put(chain, "x")
    until(lambda: len(service.running) == 1)
    put(chain, "y1", "y2", sid="ef" * 16)
    r = chain.post("/jobs", json={"lesson_id": "L1", "by_part": True, "session": SID, "part_keys": ["x:1", "z:1"],
                                  "audio_urls": ["https://example.test/x", "https://example.test/z"]}, headers=H)
    until(lambda: len(service.waiting) == 3)
    assert chain.get("/health").json()["queued"] == 3
    chain.hold = False
    assert wait(chain, r.json()["job_id"])["status"] == "done"
    until(lambda: len(chain.made) == 4)
    assert chain.made == ["x", "z", "y1", "y2"]


def test_a_discarded_recording_is_forgotten(chain):
    chain.hold = True
    put(chain, "a", "b")
    until(lambda: len(service.running) == 1)
    assert chain.delete(f"/sessions/{SID}", headers=H).status_code == 204
    chain.hold = False
    until(lambda: not service.running)
    time.sleep(0.1)
    assert chain.made == ["a"] and service.sessions == {} and not service.waiting
    assert chain.delete(f"/sessions/{SID}", headers=H).status_code == 204  # again: fine


def test_an_old_session_is_dropped(chain):
    put(chain, "a")
    service.sessions[SID]["seen"] -= service.SESSION_TTL + 1
    put(chain, "b", sid="cd" * 16)
    assert list(service.sessions) == ["cd" * 16]


def test_imported_audio_is_cut_here(chain, monkeypatch, tmp_path):
    def join(files, work):
        work.mkdir(parents=True)
        (work / "j.wav").write_text("joined")
        return work / "j.wav"

    def cut(wav, work):
        assert wav.read_text() == "joined"
        work.mkdir(parents=True)
        for n in ("p0", "p1"):
            (work / n).write_text(n)
        return [work / "p0", work / "p1"]

    monkeypatch.setattr(runner, "join", join)
    monkeypatch.setattr(runner, "cut", cut)
    r = chain.post("/jobs", json={"lesson_id": "L1", "by_part": True, "audio_urls": [URLS[:2], URLS[2]]}, headers=H)
    res = wait(chain, r.json()["job_id"])
    assert res["status"] == "done" and res["turns"] == ["p0", "p1"]
    assert not list(service.WORK.iterdir())


@pytest.mark.parametrize("over", [
    {"by_part": False}, {"session": None}, {"part_keys": ["a"]}, {"part_keys": ["a", "a"]}, {"session": "../x"},
    {"audio_urls": [["https://x/a", "https://x/b"], "https://x/c"]},
])
def test_bad_part_jobs_are_refused(chain, over):
    body = {"lesson_id": "L1", "by_part": True, "session": SID, "part_keys": ["a", "b"],
            "audio_urls": ["https://x/a", "https://x/b"], **over}
    assert chain.post("/jobs", json=body, headers=H).status_code == 422


def test_sessions_need_the_token(chain):
    assert chain.put(f"/sessions/{SID}/parts", json={"parts": [{"key": "a", "audio_url": "https://x/a"}]}).status_code == 401
    assert chain.delete(f"/sessions/{SID}").status_code == 401


def post(c, *names, sid=SID):
    body = {"lesson_id": "L1", "by_part": True, "session": sid, "part_keys": [f"{n}:1" for n in names],
            "audio_urls": [f"https://example.test/{n}" for n in names]}
    return c.post("/jobs", json=body, headers=H).json()


def state(c, jid):
    return c.get(f"/jobs/{jid}", headers=H).json()


def test_one_part_that_cannot_be_read_does_not_lose_the_lesson(chain):
    chain.unreadable = {"b"}
    res, _ = finish_lesson(chain, "a", "b", "c")
    assert res["status"] == "done" and res["turns"] == ["a", "c"] and chain.made.count("b") == 2
    assert [p["audio_s"] for p in chain.parts] == [300, 290, 300] and chain.parts[1]["missing"]
    res, _ = finish_lesson(chain, "d", "b", sid="cd" * 16)  # half of it
    assert res["status"] == "failed" and "bad audio" in res["error"]


def test_the_next_job_uses_the_parts_the_failed_one_made(chain):
    chain.fail = {"c": 2}
    assert finish_lesson(chain, "a", "b", "c", "d")[0]["status"] == "failed"
    until(lambda: not service.running)
    res, _ = finish_lesson(chain, "a", "b", "c", "d")
    assert res["turns"] == ["a", "b", "c", "d"] and service.sessions == {}
    assert chain.made.count("a") == chain.made.count("b") == 1 and chain.made.count("c") == 3


def test_audio_that_could_not_be_fetched_is_fetched_again_after_a_pause(chain, monkeypatch):
    monkeypatch.setattr(service, "RETRY_WAIT_S", 0.3)
    chain.fail = {"a": 1}
    t = time.monotonic()
    assert finish_lesson(chain, "a")[0]["status"] == "done" and time.monotonic() - t >= 0.3


def test_a_job_is_running_when_its_first_piece_is(chain):
    chain.hold = True
    put(chain, "x")
    until(lambda: len(service.running) == 1)
    job = post(chain, "y", sid="cd" * 16)
    assert job["status"] == "queued" and job["position"] == 1
    until(lambda: len(service.waiting) == 1)
    assert state(chain, job["job_id"])["status"] == "queued"
    other = post(chain, "x")  # its part is being made already
    until(lambda: state(chain, other["job_id"])["status"] == "running")
    chain.hold = False
    assert wait(chain, job["job_id"])["status"] == "done"
    wait(chain, other["job_id"])


def test_finished_lessons_take_turns(chain):
    chain.hold = True
    long = post(chain, *(f"i{n}" for n in range(6)))
    until(lambda: len(service.waiting) == 5)
    short = post(chain, "s", sid="cd" * 16)
    until(lambda: len(service.waiting) == 6)
    whole = chain.post("/jobs", json={"lesson_id": "L2", "audio_url": URLS[0]}, headers=H).json()
    chain.hold = False
    ran = [wait(chain, j["job_id"])["status"] for j in (short, whole)]
    assert ran == ["done", "done"] and wait(chain, long["job_id"])["status"] == "done"
    assert chain.made.index("s") <= 2
    assert service.jobs[whole["job_id"]]["finished"] < service.jobs[long["job_id"]]["finished"]


def test_a_discard_stops_the_job_at_work_on_the_session(chain):
    chain.hold = True
    job = post(chain, "a", "b")
    until(lambda: len(service.running) == 1 and len(service.waiting) == 1)
    assert chain.delete(f"/sessions/{SID}", headers=H).status_code == 204
    chain.hold = False
    res = wait(chain, job["job_id"])
    assert res["status"] == "failed" and "dropped" in res["error"] and chain.made in ([], ["a"])
    assert service.sessions == {}


def test_two_jobs_of_one_lesson_share_the_session(chain):
    """The backend posts again when it lost sight of the first job."""
    chain.hold = True
    one, two = post(chain, "a", "b"), post(chain, "a", "b")
    until(lambda: service.sessions[SID]["jobs"] == 2)
    chain.hold = False
    assert wait(chain, one["job_id"])["status"] == wait(chain, two["job_id"])["status"] == "done"
    assert chain.made == ["a", "b"] and service.sessions == {}


def test_an_idle_session_goes_by_itself_but_not_under_a_job(chain, monkeypatch):
    put(chain, "a")
    until(lambda: chain.made == ["a"])
    service.sessions[SID]["seen"] -= service.SESSION_TTL + 1
    service.sessions[SID]["jobs"] = 1
    service.sweep()
    assert SID in service.sessions
    service.sessions[SID]["jobs"] = 0
    monkeypatch.setattr(service, "SWEEP_S", 0.02)
    with TestClient(service.app):  # a fresh start reads SWEEP_S; nobody calls it
        service.sessions[SID] = service.new_session()
        service.sessions[SID]["seen"] = 0
        until(lambda: service.sessions == {})


def test_state_is_touched_on_the_event_loop_only():
    """A plain `def` handler runs in a thread: it met "Set changed size during iteration"."""
    ours = [r for r in service.app.routes if getattr(r, "endpoint", None) and r.endpoint.__module__ == "service"]
    assert len(ours) == 5 and all(inspect.iscoroutinefunction(r.endpoint) for r in ours)


def test_by_part_knows_two_speakers_only(chain):
    body = {"lesson_id": "L1", "audio_url": URLS[0], "speakers": 3}
    assert chain.post("/jobs", json={**body, "by_part": True}, headers=H).status_code == 422
    assert chain.post("/jobs", json=body, headers=H).status_code == 202


# ── the tutor's voice sample ──


def answer(status):
    return httpx.HTTPStatusError("x", request=httpx.Request("GET", "https://x/v"), response=httpx.Response(status))


@pytest.mark.parametrize(("errors", "asked", "sample"), [
    ([], 1, ("voice", None)),
    ([answer(404)], 1, (None, "it could not be fetched")),  # the tutor deleted it: not asked again
    ([ValueError("over 5 MB")], 1, (None, "it could not be fetched")),
    ([answer(503)], 2, ("voice", None)),
    ([httpx.ConnectError("x"), httpx.ConnectError("x")], 2, (None, "it could not be fetched")),
])
def test_a_by_part_job_goes_on_without_a_sample_it_cannot_have(chain, errors, asked, sample):
    chain.sample_errors = errors
    body = {"lesson_id": "L1", "by_part": True, "session": SID, "part_keys": ["a:1"],
            "audio_urls": ["https://example.test/a"], "voice_sample_url": "https://example.test/voice?X-Amz-Signature=sv"}
    jid = chain.post("/jobs", json=body, headers=H).json()["job_id"]
    assert wait(chain, jid)["status"] == "done" and chain.sample == sample
    of_sample = [f for f in chain.fetched if "voice" in f[0]]
    assert of_sample == [(body["voice_sample_url"], service.MAX_SAMPLE_BYTES)] * asked
    assert chain.fetched[-1] == of_sample[-1]  # after the parts: one deleted during the lesson is not used
    assert "Signature" not in str(service.jobs[jid]) and not list(service.WORK.iterdir())
