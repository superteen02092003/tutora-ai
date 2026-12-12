import os
import sys
import time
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

    async def fake_fetch(url, dest):
        dest.write_bytes(b"x")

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
