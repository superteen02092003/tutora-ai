"""Transcriber service (build plan P1): the backend posts a lesson, polls, takes the turns.

    POST /jobs        {lesson_id, audio_url | audio_urls, voice_sample_url?, speakers?}  -> {job_id, status, position}
                      (by_part, session, part_keys: below)
    GET  /jobs/{id}   -> {status: queued|running|done|failed, turns?, naming, unsure, qc, timing_s, error?}
    PUT  /sessions/{id}/parts   {parts: [{key, audio_url}]}  -> {parts: {key: queued|running|done|failed}}
    DELETE /sessions/{id}
    GET  /health      -> {ok, queued, running, oldest_wait_s}   (no token: for the uptime check)

**Part by part (decision 2026-11-28, items 1 and 3).** While a lesson is recorded the backend puts each 5-minute file
in the lesson's session as it arrives, and it is transcribed at once. At the end the backend posts the job with
`by_part: true`, `session`, and one `part_keys` entry per link: the parts already done are used as they are, the rest
(the last one, or all of them after a restart of this service) are made from the links, and the parts are put together
(link.py finds who is who across parts). So the answer is ready shortly after the last part, and memory does not grow
with the lesson. `by_part: true` without keys is for imported audio: it is joined, cut in 5-minute parts here, and goes
the same way. Without `by_part` the whole lesson is one piece, as before.

`voice_sample_url` is a clip of the tutor alone: the voice most like it is the tutor. In a `by_part` job a sample that is
gone, unreadable or like nobody in the lesson does not fail the job; the tutor is then who talks most, and the QC flag
`K12 voice sample not used` says so. `unsure` can be true with `naming: voice_sample` too, with the flag K10: the voice like
the sample talks much less than the other, or is the only one. The clip and its print are deleted with the job; neither
is ever sent out.

`audio_urls` is one lesson recorded in several files, in order: they are joined here into one audio before anything
else, so the speakers are told apart and named once over the whole lesson, and turn times count from its start. An item
is one link (one file) or a list of links: one file cut in byte chunks, in order, whose bytes are put back together.

Every call but /health needs `Authorization: Bearer $TRANSCRIBER_TOKEN`.
One waiting line, WORKERS pieces of work at a time (default 1: a 1 h 41 min lesson in one piece peaks at 3.9 GB RAM on
the 8 GB server, 2026-12-12); what a finished lesson waits for goes before the parts of lessons still running, and finished
lessons take turns. Audio is fetched into a job folder and the folder is deleted when the job ends; results stay in
memory only, for RESULT_TTL_H hours (default 24), then are dropped; a session not touched for SESSION_TTL_H hours (6)
too. Nothing about a lesson is written to disk past its job.
"""
from __future__ import annotations

import asyncio
import hmac
import itertools
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Path as UrlPath
from pydantic import BaseModel, Field, model_validator

import runner

log = logging.getLogger("uvicorn.error")
TOKEN = os.environ.get("TRANSCRIBER_TOKEN", "")
WORKERS = int(os.environ.get("WORKERS", "1"))
TTL = float(os.environ.get("RESULT_TTL_H", "24")) * 3600
SESSION_TTL = float(os.environ.get("SESSION_TTL_H", "6")) * 3600
WORK = Path(os.environ.get("WORK_DIR", tempfile.gettempdir())) / "transcriber-jobs"
MAX_BYTES = int(os.environ.get("MAX_AUDIO_MB", "400")) * 1024 * 1024  # a whole lesson, all its files together
MAX_SAMPLE_BYTES = 5 * 1024 * 1024  # a minute of the tutor is about 0.5 MB
MAX_LINKS = 500  # over all files and chunks; the app closes a file every 5 minutes

FIRST, LATER = 0, 1  # in the waiting line: what a finished lesson waits for; a part of a lesson still running
TRIES = 3  # of one part of a session
RETRY_WAIT_S = 10.0  # before audio that could not be fetched is fetched again
SWEEP_S = 300.0

jobs: dict[str, dict] = {}
sessions: dict[str, dict] = {}  # id -> new_session(), its "parts" {key: Task}
queue: asyncio.PriorityQueue  # of (FIRST | LATER, place, number, Task); made in lifespan, inside the running loop
# The place of the FIRST piece taken last. A finished lesson's pieces get this place and the ones after it, so lessons
# take turns, a piece each: one with a single part left, or a whole lesson in one piece, does not wait for all 48 parts
# of an import.
line_at = 0
waiting: set[Task] = set()
running: set[Task] = set()
together: set[asyncio.Task] = set()  # the by-part jobs being put together
number = itertools.count()


class Task:
    """One piece of work in the waiting line. `run` gets a folder of its own, deleted afterwards."""

    def __init__(self, run: Callable[[Path], Awaitable[dict]]) -> None:
        self.run: Callable[[Path], Awaitable[dict]] | None = run
        self.status = "new"
        self.created = time.time()
        self.tries = 0
        self.result: dict | None = None
        self.error: str | None = None
        self.unreadable = False  # the error is the part's own (runner.PartError), not the network's or the disk's
        self.audio_s: float | None = None
        self.users: list[dict] = []  # the jobs that wait for it
        self.ended = asyncio.Event()

    def put(self, order: int, place: int = 0) -> None:
        """In the line, or further to the front when it waits already."""
        if self.status in ("running", "done"):
            return
        if self.status != "queued":
            self.status, self.created, self.error = "queued", time.time(), None
            self.ended.clear()
            waiting.add(self)
        queue.put_nowait((order, place, next(number), self))

    def drop(self) -> None:
        """Nobody needs it any more: the line passes over it."""
        waiting.discard(self)
        self.run = None
        if self.status == "queued":
            self.status = "dropped"
        self.ended.set()


HttpsUrl = Annotated[str, Field(pattern=r"^https://")]
SESSION_ID = r"^[0-9a-f]{16,64}$"
PartKey = Annotated[str, Field(min_length=1, max_length=64)]
Chunks = Annotated[list[HttpsUrl], Field(min_length=1, max_length=MAX_LINKS)]


class JobIn(BaseModel):
    lesson_id: str = Field(min_length=1, max_length=100)
    audio_url: HttpsUrl | None = None
    audio_urls: list[HttpsUrl | Chunks] | None = Field(default=None, min_length=1, max_length=MAX_LINKS)
    voice_sample_url: str | None = Field(default=None, pattern=r"^https://")
    speakers: int = Field(default=2, ge=1, le=4)
    by_part: bool = False
    session: str | None = Field(default=None, pattern=SESSION_ID)
    part_keys: list[PartKey] | None = Field(default=None, max_length=MAX_LINKS)

    @model_validator(mode="after")
    def one_source(self) -> JobIn:
        if (self.audio_url is None) == (self.audio_urls is None):
            raise ValueError("send audio_url or audio_urls, not both")
        if sum(len(u) if isinstance(u, list) else 1 for u in self.audio_urls or []) > MAX_LINKS:
            raise ValueError(f"more than {MAX_LINKS} links")
        if self.part_keys is not None:
            urls = self.audio_urls or [self.audio_url]
            if not self.by_part or self.session is None or len(self.part_keys) != len(urls):
                raise ValueError("part_keys needs by_part, session and one key per file")
            if len(set(self.part_keys)) != len(self.part_keys) or any(isinstance(u, list) for u in urls):
                raise ValueError("a part is one file with a key of its own")
        if self.by_part and self.speakers != 2:
            raise ValueError("by_part knows two speakers only")
        return self


class PartIn(BaseModel):
    key: PartKey
    audio_url: HttpsUrl


class PartsIn(BaseModel):
    parts: list[PartIn] = Field(min_length=1, max_length=MAX_LINKS)


def auth(authorization: str = Header(default="")) -> None:
    if not TOKEN:
        raise HTTPException(503, "TRANSCRIBER_TOKEN is not set")
    if not hmac.compare_digest(authorization, f"Bearer {TOKEN}"):
        raise HTTPException(401, "bad token")


async def fetch(url: str, dest: Path, limit: int) -> None:
    """Download to the end of `dest` (a file cut in chunks is fetched chunk by chunk into one file); more than `limit`
    bytes is refused. The bytes go to disk as they come, so no file is held in memory."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300), follow_redirects=True) as c:
        async with c.stream("GET", url) as r:
            r.raise_for_status()
            n = 0
            with open(dest, "ab") as f:
                async for chunk in r.aiter_bytes(1 << 20):
                    n += len(chunk)
                    if n > limit:
                        raise ValueError(f"audio over {MAX_BYTES >> 20} MB")
                    f.write(chunk)


async def fetch_lesson(req: dict, d: Path) -> Path:
    """The lesson as one audio file: the one file as it is, or several joined in the order given."""
    files, left = [], MAX_BYTES
    for i, item in enumerate(req.get("audio_urls") or [req["audio_url"]]):
        f = d / f"audio-{i:04d}"
        size = 0
        for url in [item] if isinstance(item, str) else item:
            await fetch(url, f, left - size)
            size = f.stat().st_size
        left -= size
        files.append(f)
    if len(files) == 1:
        return files[0]
    return await asyncio.to_thread(runner.join, files, d / "joined")


async def fetch_sample(url: str, dest: Path) -> str | None:
    """The tutor's voice sample in `dest`; or why it could not be had, which never fails a lesson: the tutor may have
    deleted it since the job was sent. Asked twice when it is the network's or the storage's fault."""
    for last in (False, True):
        dest.unlink(missing_ok=True)
        try:
            await fetch(url, dest, MAX_SAMPLE_BYTES)
            return None
        except Exception as e:  # noqa: BLE001
            log.warning("transcriber voice sample not fetched: %s", type(e).__name__)
            gone = isinstance(e, ValueError) or (
                isinstance(e, httpx.HTTPStatusError) and e.response.status_code < 500)
            if gone or last:
                break
            await asyncio.sleep(RETRY_WAIT_S)
    dest.unlink(missing_ok=True)
    return "it could not be fetched"


def scrub(e: Exception) -> str:
    """A presigned link carries a signature: never echo its query string back."""
    msg = re.sub(r"(https?://[^\s?'\"]+)\?[^\s'\"]*", r"\1?…", str(e))
    return f"{type(e).__name__}: {msg[:500]}"


def part_of_link(url: str) -> Task:
    async def run(d: Path) -> dict:
        await fetch(url, d / "audio", MAX_BYTES)
        return await asyncio.to_thread(runner.run_part, d / "audio", d / "out")
    return Task(run)


def part_of_file(f: Path) -> Task:
    async def run(d: Path) -> dict:
        return await asyncio.to_thread(runner.run_part, f, d / "out")
    return Task(run)


async def result_of(task: Task) -> dict:
    """Wait for a piece of work; its error as an exception."""
    await task.ended.wait()
    if task.status != "done" or task.result is None:
        raise runner.ChainError(task.error or "dropped")
    return task.result


def begin(j: dict) -> None:
    if j["status"] == "queued":
        j.update(status="running", started=time.time())


def need(j: dict, task: Task) -> Task:
    """The job waits for this piece: it is running from the moment its first piece is."""
    task.users.append(j)
    if task.status == "running":
        begin(j)
    return task


async def all_parts(j: dict, make: list[Callable[[], Task]], have: list[Task | None],
                    keep: Callable[[int, Task], None] = lambda i, t: None) -> list[dict]:
    """Every part's result, in order: the one there is, else (or when it failed) one made now, tried twice. A part that
    cannot be read twice is left out, and `finish` says so; with half of them or more left out the lesson has failed,
    as it has when audio cannot be fetched twice. `keep` is told of each piece made here."""
    tasks: list[Task] = []

    def made(i: int) -> Task:
        t = make[i]()
        keep(i, t)
        return t
    try:
        for i, t in enumerate(have):
            tasks.append(need(j, t if t is not None and t.status not in ("failed", "dropped") else made(i)))
        place = line_at
        for t in tasks:
            if t.status not in ("running", "done"):
                t.put(FIRST, place)
                place += 1
        out, lost = [], 0
        for i in range(len(make)):
            await tasks[i].ended.wait()
            if tasks[i].status == "failed":
                if not tasks[i].unreadable:
                    await asyncio.sleep(RETRY_WAIT_S)  # storage or the network: a moment later it may be back
                tasks[i] = need(j, made(i))
                tasks[i].put(FIRST, line_at)
                await tasks[i].ended.wait()
            t = tasks[i]
            if t.status == "failed" and t.unreadable:
                lost += 1
                if 2 * lost >= len(make):
                    raise runner.ChainError(t.error)
                out.append(runner.missing_part(t.audio_s))
            else:
                out.append(await result_of(t))
        return out
    except BaseException:  # the job failed, or the service stops: what only this job waits for is not needed
        for t in tasks:
            t.users = [u for u in t.users if u is not j]
            if t not in have and not t.users and t.status == "queued":
                t.drop()
        raise


async def work_by_part(jid: str) -> None:
    """Put a lesson together from its parts. Waits outside the line, so it never holds a worker. The parts made here go
    in the lesson's session too, so another job of the same lesson, after a failure, finds them."""
    j = jobs[jid]
    req, d = j["req"], WORK / jid
    s = None
    if req["session"]:
        s = sessions.setdefault(req["session"], new_session())
        s["jobs"] += 1
    try:
        d.mkdir(parents=True, exist_ok=True)
        if req["part_keys"] is not None:
            keys, known = req["part_keys"], s["parts"]
            urls = req["audio_urls"] or [req["audio_url"]]
            parts = await all_parts(j, [lambda u=u: part_of_link(u) for u in urls], [known.get(k) for k in keys],
                                    lambda i, t: known.update({keys[i]: t}))
        else:
            async def prepare(_: Path) -> dict:
                audio = await fetch_lesson(req, d)
                joined = audio if audio.suffix == ".wav" else await asyncio.to_thread(runner.join, [audio], d / "joined")
                return {"files": await asyncio.to_thread(runner.cut, joined, d / "parts")}
            ready = need(j, Task(prepare))
            ready.put(FIRST, line_at)
            files = (await result_of(ready))["files"]
            parts = await all_parts(j, [lambda f=f: part_of_file(f) for f in files], [None] * len(files))

        sample, sample_lost = None, None
        if req.get("voice_sample_url"):  # only now, so a sample deleted during the lesson is not used
            sample = d / "sample"
            sample_lost = await fetch_sample(req["voice_sample_url"], sample)

        async def put_together(w: Path) -> dict:
            return await asyncio.to_thread(runner.finish, parts, w / "out", None if sample_lost else sample, sample_lost)
        last = need(j, Task(put_together))
        last.put(FIRST, line_at)
        res = dict(await result_of(last))
        if s is not None and s["gone"]:
            raise runner.ChainError("dropped")
        res["timing_s"] = {**res["timing_s"], "total": round(time.time() - j["created"])}
        j.update(status="done", **res)
        log.info("transcriber job %s lesson %s done by part: %d parts, %d not readable, %d turns, %s", jid,
                 req["lesson_id"], len(parts), sum(bool(p.get("missing")) for p in parts), len(res["turns"]),
                 res["timing_s"])
    except Exception as e:  # noqa: BLE001 — every failure goes back to the backend as a failed job
        j.update(status="failed", error=scrub(e))
        log.warning("transcriber job %s lesson %s failed: %s", jid, req["lesson_id"], j["error"])
    finally:
        forget_links(j)
        shutil.rmtree(d, ignore_errors=True)
        if s is not None:
            s["jobs"] -= 1
            s["seen"] = time.time()
            s["over"] = s["over"] or j["status"] == "done"
            if s["over"] and not s["jobs"] and sessions.get(req["session"]) is s:
                end_session(req["session"])


def new_session() -> dict:
    """`jobs`: how many wait for its parts now; `over`: a job is done with it; `gone`: the recording was discarded."""
    return {"parts": {}, "seen": time.time(), "jobs": 0, "over": False, "gone": False}


def forget_links(j: dict) -> None:
    j["finished"] = time.time()
    for k in ("audio_url", "audio_urls", "voice_sample_url"):  # presigned links are not kept
        j["req"].pop(k, None)


def end_session(sid: str) -> None:
    s = sessions.pop(sid, None)
    if s is not None:
        s["gone"] = True  # a job still at work on it stops
        for t in s["parts"].values():
            t.drop()


async def work_one(jid: str) -> None:
    j = jobs[jid]
    j.update(status="running", started=time.time())
    d = WORK / jid
    try:
        d.mkdir(parents=True, exist_ok=True)
        audio = await fetch_lesson(j["req"], d)
        sample = None
        if j["req"].get("voice_sample_url"):
            sample = d / "sample"
            await fetch(j["req"]["voice_sample_url"], sample, MAX_BYTES)
        res = await asyncio.to_thread(runner.run, audio, d / "out", sample, j["req"]["speakers"])
        j.update(status="done", **res)
        log.info("transcriber job %s lesson %s done: %d turns, %s", jid, j["req"]["lesson_id"], len(res["turns"]),
                 res["timing_s"])
    except Exception as e:  # noqa: BLE001 — every failure goes back to the backend as a failed job
        j.update(status="failed", error=scrub(e))
        log.warning("transcriber job %s lesson %s failed: %s", jid, j["req"]["lesson_id"], j["error"])
    finally:
        forget_links(j)
        shutil.rmtree(d, ignore_errors=True)


async def worker() -> None:
    global line_at
    while True:
        order, place, _, task = await queue.get()
        if task.status != "queued" or task.run is None:
            continue  # done from a place nearer the front, or dropped
        if order == FIRST:
            line_at = max(line_at, place)
        task.status = "running"
        task.tries += 1
        for j in task.users:
            begin(j)
        waiting.discard(task)
        running.add(task)
        d = WORK / uuid.uuid4().hex
        try:
            d.mkdir(parents=True, exist_ok=True)
            task.result = await task.run(d)
            task.status = "done"
        except Exception as e:  # noqa: BLE001 — told to whoever waits for it
            task.status, task.error = "failed", scrub(e)
            task.unreadable, task.audio_s = isinstance(e, runner.PartError), getattr(e, "audio_s", None)
            log.warning("transcriber piece failed: %s", task.error)
        finally:
            task.run, task.users = None, []  # `run` holds the link
            running.discard(task)
            shutil.rmtree(d, ignore_errors=True)
            task.ended.set()


def sweep() -> None:
    now = time.time()
    for jid in [k for k, j in jobs.items() if j.get("finished") and now - j["finished"] > TTL]:
        jobs.pop(jid, None)
    for sid in [k for k, s in sessions.items() if not s["jobs"] and now - s["seen"] > SESSION_TTL]:
        end_session(sid)


async def sweeping() -> None:
    """So that a limit holds on a night when nobody calls."""
    while True:
        await asyncio.sleep(SWEEP_S)
        sweep()


@asynccontextmanager
async def lifespan(_: FastAPI):
    global queue, line_at
    queue, line_at = asyncio.PriorityQueue(), 0
    sessions.clear()
    waiting.clear()
    running.clear()
    shutil.rmtree(WORK, ignore_errors=True)  # a restart leaves no audio behind
    WORK.mkdir(parents=True, exist_ok=True)
    if os.environ.get("WARM_DIARISER", "1") == "1" and os.environ.get("WARM_AT_START", "1") == "1":
        asyncio.get_running_loop().run_in_executor(None, runner.DIAR.start)  # load models before the first job
    tasks = [asyncio.create_task(sweeping()), *(asyncio.create_task(worker()) for _ in range(WORKERS))]
    yield
    for t in [*tasks, *together]:
        t.cancel()


app = FastAPI(title="TopTutor transcriber", lifespan=lifespan)


# Every handler is `async def`: the jobs, the sessions and the line are touched on the event loop only, never in a thread.


@app.get("/health")
async def health() -> dict:
    """Counts pieces of work, not lessons: a part, the joining of a lesson, or a whole lesson in one piece."""
    return {"ok": True, "queued": len(waiting), "running": len(running),
            "oldest_wait_s": round(time.time() - min(t.created for t in waiting)) if waiting else 0}


@app.put("/sessions/{sid}/parts", dependencies=[Depends(auth)], status_code=202)
async def put_parts(body: PartsIn, sid: str = UrlPath(pattern=SESSION_ID)) -> dict:
    """The parts of a lesson still being recorded, all that are uploaded so far: a part known already is left alone, one
    that failed is tried again, up to TRIES times."""
    sweep()
    s = sessions.setdefault(sid, new_session())
    s["seen"] = time.time()
    for p in body.parts:
        t = s["parts"].get(p.key)
        if t is None or t.status == "dropped" or (t.status == "failed" and t.tries < TRIES):
            new = part_of_link(p.audio_url)
            new.tries = t.tries if t is not None else 0
            s["parts"][p.key] = new
            new.put(LATER)
    return {"parts": {p.key: s["parts"][p.key].status for p in body.parts}}


@app.delete("/sessions/{sid}", dependencies=[Depends(auth)], status_code=204)
async def delete_session(sid: str = UrlPath(pattern=SESSION_ID)) -> None:
    """The recording was discarded: forget what was said in it."""
    end_session(sid)


@app.post("/jobs", dependencies=[Depends(auth)], status_code=202)
async def create(body: JobIn) -> dict:
    sweep()
    jid = uuid.uuid4().hex
    jobs[jid] = {"status": "queued", "created": time.time(), "req": body.model_dump()}
    if body.by_part:
        t = asyncio.create_task(work_by_part(jid))
        together.add(t)
        t.add_done_callback(together.discard)
    else:
        async def whole(_: Path) -> dict:
            await work_one(jid)
            return {}
        Task(whole).put(FIRST, line_at)
    return {"job_id": jid, "status": "queued", "position": len(waiting) + body.by_part}  # itself included


@app.get("/jobs/{jid}", dependencies=[Depends(auth)])
async def get(jid: str) -> dict:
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
