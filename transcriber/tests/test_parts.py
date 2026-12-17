"""Part by part: sessions fed while a lesson is recorded, the job that puts it together, and who is who across parts."""
import array
import math
import random
import time
import wave

import pytest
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
    who, secs, close = link.name(parts, **kw)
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
    who, _, _ = link.name(parts)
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


def test_one_part_and_one_voice():
    assert link.name([part(0, _0="T:100")])[0] == {(0, "0"): "GS"}


# ── the parts put together ──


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
    c.made, c.fail, c.hold = [], {}, False

    async def fetch(url, dest, limit):
        dest.write_text(url.split("?")[0].rsplit("/", 1)[1])

    def run_part(audio, work, speakers=2):
        n = audio.read_text()
        while c.hold:
            time.sleep(0.01)
        c.made.append(n)
        if c.fail.get(n, 0):
            c.fail[n] -= 1
            raise runner.ChainError("bad part")
        return {"audio_s": 300.0, "speech": [], "turns": [n], "voices": {}, "sec": 1.0}

    def finish(parts, work, sample=None):
        return {"turns": [p["turns"][0] for p in parts], "naming": "most_talk", "unsure": True, "qc": None,
                "timing_s": {"parts": len(parts), "finish": 0}}

    monkeypatch.setattr(service, "fetch", fetch)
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
