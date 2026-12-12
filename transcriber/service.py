"""Transcriber service (build plan P1): the backend posts a lesson, polls, takes the turns.

    POST /jobs        {lesson_id, audio_url, voice_sample_url?, speakers?}  -> {job_id, status, position}
    GET  /jobs/{id}   -> {status: queued|running|done|failed, turns?, naming, unsure, qc, timing_s, error?}
    GET  /health      -> {ok, queued, running, oldest_wait_s}   (no token: for the uptime check)

Every call but /health needs `Authorization: Bearer $TRANSCRIBER_TOKEN`.
One waiting line, WORKERS jobs at a time (default 1: a 1 h 41 min lesson peaks at 3.9 GB RAM on the 8 GB server,
2026-12-12). Audio is fetched into a job folder and the folder is deleted when the job ends; results stay in memory
only, for RESULT_TTL_H hours (default 24), then are dropped. Nothing about a lesson is written to disk past its job.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

import runner

log = logging.getLogger("uvicorn.error")
TOKEN = os.environ.get("TRANSCRIBER_TOKEN", "")
WORKERS = int(os.environ.get("WORKERS", "1"))
TTL = float(os.environ.get("RESULT_TTL_H", "24")) * 3600
WORK = Path(os.environ.get("WORK_DIR", tempfile.gettempdir())) / "transcriber-jobs"
MAX_BYTES = int(os.environ.get("MAX_AUDIO_MB", "400")) * 1024 * 1024

jobs: dict[str, dict] = {}
queue: asyncio.Queue[str]  # made in lifespan, inside the running loop


class JobIn(BaseModel):
    lesson_id: str = Field(min_length=1, max_length=100)
    audio_url: str = Field(pattern=r"^https://")
    voice_sample_url: str | None = Field(default=None, pattern=r"^https://")
    speakers: int = Field(default=2, ge=1, le=4)


def auth(authorization: str = Header(default="")) -> None:
    if not TOKEN:
        raise HTTPException(503, "TRANSCRIBER_TOKEN is not set")
    if not hmac.compare_digest(authorization, f"Bearer {TOKEN}"):
        raise HTTPException(401, "bad token")


async def fetch(url: str, dest: Path) -> None:
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300), follow_redirects=True) as c:
        async with c.stream("GET", url) as r:
            r.raise_for_status()
            n = 0
            with open(dest, "wb") as f:
                async for chunk in r.aiter_bytes(1 << 20):
                    n += len(chunk)
                    if n > MAX_BYTES:
                        raise ValueError(f"audio over {MAX_BYTES >> 20} MB")
                    f.write(chunk)


async def work_one(jid: str) -> None:
    j = jobs[jid]
    j.update(status="running", started=time.time())
    d = WORK / jid
    try:
        d.mkdir(parents=True, exist_ok=True)
        audio = d / "audio"
        await fetch(j["req"]["audio_url"], audio)
        sample = None
        if j["req"].get("voice_sample_url"):
            sample = d / "sample"
            await fetch(j["req"]["voice_sample_url"], sample)
        res = await asyncio.to_thread(runner.run, audio, d / "out", sample, j["req"]["speakers"])
        j.update(status="done", **res)
        log.info("transcriber job %s lesson %s done: %d turns, %s", jid, j["req"]["lesson_id"], len(res["turns"]),
                 res["timing_s"])
    except Exception as e:  # noqa: BLE001 — every failure goes back to the backend as a failed job
        # A presigned link carries a signature: never echo its query string back.
        msg = re.sub(r"(https?://[^\s?'\"]+)\?[^\s'\"]*", r"\1?…", str(e))
        j.update(status="failed", error=f"{type(e).__name__}: {msg[:500]}")
        log.warning("transcriber job %s lesson %s failed: %s", jid, j["req"]["lesson_id"], j["error"])
    finally:
        j["finished"] = time.time()
        j["req"].pop("audio_url", None)  # presigned links are not kept
        j["req"].pop("voice_sample_url", None)
        shutil.rmtree(d, ignore_errors=True)


async def worker() -> None:
    while True:
        jid = await queue.get()
        try:
            await work_one(jid)
        finally:
            queue.task_done()


def sweep() -> None:
    now = time.time()
    for jid in [k for k, j in jobs.items() if j.get("finished") and now - j["finished"] > TTL]:
        jobs.pop(jid, None)


@asynccontextmanager
async def lifespan(_: FastAPI):
    global queue
    queue = asyncio.Queue()
    shutil.rmtree(WORK, ignore_errors=True)  # a restart leaves no audio behind
    WORK.mkdir(parents=True, exist_ok=True)
    if os.environ.get("WARM_DIARISER", "1") == "1" and os.environ.get("WARM_AT_START", "1") == "1":
        asyncio.get_running_loop().run_in_executor(None, runner.DIAR.start)  # load models before the first job
    tasks = [asyncio.create_task(worker()) for _ in range(WORKERS)]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="TopTutor transcriber", lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    waiting = [j["created"] for j in jobs.values() if j["status"] == "queued"]
    return {"ok": True, "queued": len(waiting), "running": sum(j["status"] == "running" for j in jobs.values()),
            "oldest_wait_s": round(time.time() - min(waiting)) if waiting else 0}


@app.post("/jobs", dependencies=[Depends(auth)], status_code=202)
async def create(body: JobIn) -> dict:
    sweep()
    jid = uuid.uuid4().hex
    jobs[jid] = {"status": "queued", "created": time.time(), "req": body.model_dump()}
    await queue.put(jid)
    return {"job_id": jid, "status": "queued", "position": queue.qsize()}


@app.get("/jobs/{jid}", dependencies=[Depends(auth)])
def get(jid: str) -> dict:
    sweep()
    j = jobs.get(jid)
    if j is None:
        raise HTTPException(404, "no such job (unknown, or dropped after RESULT_TTL_H)")
    out = {"job_id": jid, "lesson_id": j["req"]["lesson_id"], "status": j["status"],
           "wait_s": round((j.get("started") or time.time()) - j["created"])}
    for k in ("turns", "naming", "unsure", "qc", "timing_s", "error"):
        if k in j:
            out[k] = j[k]
    return out
