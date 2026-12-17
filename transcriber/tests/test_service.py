import os
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["TRANSCRIBER_TOKEN"] = "t0ken"
os.environ["WARM_AT_START"] = "0"  # no models on the test machine

import runner  # noqa: E402
import service  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

H = {"Authorization": "Bearer t0ken"}
BODY = {"lesson_id": "L1", "audio_url": "https://example.test/a.m4a"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "WORK", tmp_path / "jobs")
    seen = {}

    async def fake_fetch(url, dest, limit):
        seen.setdefault("fetched", []).append((url, limit))
        dest.write_bytes(b"x" * 10)

    def fake_run(audio, work, sample, speakers):
        seen.update(audio=audio, sample=sample, speakers=speakers, existed=audio.exists())
        return {"turns": [{"start": 0.0, "end": 1.0, "speaker": "GS", "text": "chào em", "unclear": False}],
                "naming": "voice_sample" if sample else "most_talk", "unsure": sample is None, "qc": None,
                "timing_s": {"total": 1}}

    monkeypatch.setattr(service, "fetch", fake_fetch)
    monkeypatch.setattr(runner, "run", fake_run)
    service.jobs.clear()
    with TestClient(service.app) as c:
        c.seen = seen
        yield c


def wait(c, jid):
    for _ in range(100):
        r = c.get(f"/jobs/{jid}", headers=H).json()
        if r["status"] in ("done", "failed"):
            return r
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_token_required(client):
    assert client.post("/jobs", json=BODY).status_code == 401
    assert client.post("/jobs", json=BODY, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/health").json()["ok"] is True


def test_job_runs_and_audio_is_deleted(client, tmp_path):
    jid = client.post("/jobs", json=BODY, headers=H).json()["job_id"]
    r = wait(client, jid)
    assert r["status"] == "done" and r["turns"][0]["speaker"] == "GS"
    assert r["naming"] == "most_talk" and r["unsure"] is True
    assert client.seen["existed"] and client.seen["sample"] is None
    assert not (tmp_path / "jobs" / jid).exists()  # the job folder, audio included, is gone
    assert "audio_url" not in service.jobs[jid]["req"]  # the presigned link is not kept


def test_voice_sample_is_used(client):
    jid = client.post("/jobs", json={**BODY, "voice_sample_url": "https://example.test/s.m4a"}, headers=H).json()["job_id"]
    r = wait(client, jid)
    assert r["naming"] == "voice_sample" and r["unsure"] is False


def test_failure_is_reported(client, monkeypatch):
    def boom(*a):
        raise runner.ChainError("diarisation found no speech")
    monkeypatch.setattr(runner, "run", boom)
    jid = client.post("/jobs", json=BODY, headers=H).json()["job_id"]
    r = wait(client, jid)
    assert r["status"] == "failed" and "no speech" in r["error"]


def test_http_urls_refused(client):
    assert client.post("/jobs", json={**BODY, "audio_url": "http://x/a"}, headers=H).status_code == 422


def test_old_results_are_dropped(client, monkeypatch):
    jid = client.post("/jobs", json=BODY, headers=H).json()["job_id"]
    wait(client, jid)
    service.jobs[jid]["finished"] -= service.TTL + 1
    assert client.get(f"/jobs/{jid}", headers=H).status_code == 404


def test_most_talk_names_the_longer_speaker(tmp_path):
    p = tmp_path / "x.rttm"
    p.write_text("SPEAKER x 1 0.0 10.0 <NA> <NA> 0 <NA> <NA>\nSPEAKER x 1 10.0 2.0 <NA> <NA> 1 <NA> <NA>\n")
    m = runner.most_talk(runner.read_rttm(p))
    assert m["tutor_label"] == "0" and [s["speaker"] for s in m["speakers"]] == ["GS", "HS"]


def test_error_hides_link_signature(client, monkeypatch):
    def boom(*a):
        raise RuntimeError("403 for url 'https://h.test/a.m4a?X-Amz-Signature=secret&X-Amz-Credential=k'")
    monkeypatch.setattr(runner, "run", boom)
    jid = client.post("/jobs", json=BODY, headers=H).json()["job_id"]
    r = wait(client, jid)
    assert "secret" not in r["error"] and "https://h.test/a.m4a?…" in r["error"]


URLS = [f"https://example.test/part-{i}.m4a?X-Amz-Signature=secret{i}" for i in (9, 10, 11)]


def test_several_files_are_one_lesson_joined_in_the_order_given(client, monkeypatch, tmp_path):
    joined = {}

    def fake_join(files, work):
        joined["names"] = [f.name for f in files]
        work.mkdir()
        out = work / "lesson.wav"
        out.write_bytes(b"joined")
        return out

    monkeypatch.setattr(runner, "join", fake_join)
    r = client.post("/jobs", json={"lesson_id": "L1", "audio_urls": URLS}, headers=H)
    assert r.status_code == 202
    jid = r.json()["job_id"]
    assert wait(client, jid)["status"] == "done"
    assert [u for u, _ in client.seen["fetched"]] == URLS
    assert [n for _, n in client.seen["fetched"]] == [service.MAX_BYTES - 10 * i for i in range(3)]  # one shared limit
    assert joined["names"] == ["audio-0000", "audio-0001", "audio-0002"]
    assert client.seen["audio"].name == "lesson.wav" and client.seen["existed"]
    assert not (tmp_path / "jobs" / jid).exists()
    assert "secret" not in str(service.jobs[jid])  # no presigned link is kept


def test_one_file_in_the_list_is_not_joined(client, monkeypatch):
    monkeypatch.setattr(runner, "join", lambda *a: pytest.fail("joined"))
    jid = client.post("/jobs", json={"lesson_id": "L1", "audio_urls": URLS[:1]}, headers=H).json()["job_id"]
    assert wait(client, jid)["status"] == "done"


@pytest.mark.parametrize("body", [
    {}, {"audio_url": URLS[0], "audio_urls": URLS}, {"audio_urls": []}, {"audio_urls": [URLS[0], "http://x/a"]},
    {"audio_urls": ["https://x/a"] * (service.MAX_FILES + 1)},
])
def test_a_job_needs_one_valid_source(client, body):
    assert client.post("/jobs", json={"lesson_id": "L1", **body}, headers=H).status_code == 422


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")


def tone(p, hz, seconds, *codec):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={hz}:duration={seconds}",
                    *codec, str(p)], check=True)
    return p


def crossings(samples):
    return sum((a < 0) != (b < 0) for a, b in zip(samples, samples[1:]))


@needs_ffmpeg
def test_join_keeps_order_and_length_across_formats(tmp_path):
    files = [tone(tmp_path / "a.m4a", 200, 3, "-c:a", "aac", "-ar", "16000", "-ac", "1"),
             tone(tmp_path / "b.mp3", 800, 2, "-ar", "44100", "-ac", "2"),
             tone(tmp_path / "c.m4a", 400, 3, "-c:a", "aac", "-ar", "16000", "-ac", "1")]
    out = runner.join(files, tmp_path / "joined")
    with wave.open(str(out)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert w.getnframes() / 16000 == pytest.approx(8, abs=0.3)
        pcm = memoryview(w.readframes(w.getnframes())).cast("h")
    # the pitch of one second inside each file: twice the frequency in zero crossings
    for at, hz in ((1, 200), (3.6, 800), (6, 400)):
        s = int(at * 16000)
        assert crossings(pcm[s:s + 16000]) == pytest.approx(2 * hz, rel=0.05)
    assert [p.name for p in (tmp_path / "joined").glob("*.wav")] == [out.name]


@needs_ffmpeg
def test_a_file_that_is_not_audio_fails_the_join(tmp_path):
    bad = tmp_path / "bad"
    bad.write_bytes(b"not audio")
    with pytest.raises(runner.ChainError):
        runner.join([tone(tmp_path / "a.m4a", 200, 1), bad], tmp_path / "joined")
