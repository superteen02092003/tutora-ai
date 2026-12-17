# transcriber — lesson audio to speaker turns, on our own server in Vietnam

Build plan P1 (`toptutor-main/60-output/02-specs/pipeline-v2-build-plan.md`). Runs the decided chain
(decision 2026-11-28): 3D-Speaker CAM++ finds 2 speakers → the tutor is named by the tutor's voice sample
(or, without one, by who talks most, marked `unsure`) → Gipformer 1.5 writes each turn → `qc_transcript.py`
gives a verdict (clean / warn / hold). Its own image: `tutora-ai`'s main image has no torch on purpose.

## API

Every call but `/health` needs `Authorization: Bearer $TRANSCRIBER_TOKEN`.

| Call | Body / answer |
|---|---|
| `POST /jobs` | `{lesson_id, audio_url \| audio_urls, voice_sample_url?, speakers?=2}`; every URL `https://` (presigned). `audio_url` is one file; `audio_urls` is one lesson in several files, in order; an item is a link, or a list of links when the file was cut in byte chunks. At most 500 links in all. Exactly one of the two, else 422. Answer 202 `{job_id, status: "queued", position}` |
| `GET /jobs/{id}` | `{status: queued\|running\|done\|failed, wait_s, turns: [{start, end, speaker: GS\|HS, text, unclear}], naming: voice_sample\|most_talk, unsure, qc, timing_s, error?}` |
| `GET /health` | `{ok, queued, running, oldest_wait_s}`; `oldest_wait_s` over 600 is the sign for a second server |

**Several files** are downloaded, decoded one by one and joined into one audio before the chain starts. The speakers
are told apart once over the whole lesson (without a voice sample the tutor is who talks most in the *lesson*, not in
each file), and turn times count from the start of the first file. So no file in storage has to hold a whole lesson.

**A file cut in byte chunks** (an imported file over the storage's size limit) is a nested list:
`"audio_urls": ["https://…/one-file", ["https://…/chunk-0", "https://…/chunk-1"]]`. The chunks are plain slices of the
file's bytes, not playable alone; they are appended in the order given, on disk, before the file is decoded. A missing
chunk cannot be seen here, so the backend checks the count before it sends the job.

**Part by part** (`by_part: true`, decision 2026-11-28). Each 5-minute part is transcribed by itself, and `link.py`
finds which voice of one part is which person in the next. Memory does not grow with the lesson.

- *While recording:* `PUT /sessions/{id}/parts {parts: [{key, audio_url}]}` with every part uploaded so far (202, the
  state of each; known ones are left alone). `id` is 16-64 hex characters of the backend's choosing. At the end
  `POST /jobs {…, by_part: true, session, part_keys}`, one key per file: what the session has is used, the rest is made
  from the links, so a restart costs time and never a lesson. `DELETE /sessions/{id}` forgets a discarded recording.
- *Imported audio:* `by_part: true` without keys; it is joined and cut here, at quiet moments.
- The line is ordered: what a finished lesson waits for comes before parts of lessons still running.
- Measured 2026-12-17 on 6 lessons of 3 tutors against the whole-lesson run: the same role for 91-99% of the speaking
  time. Without a voice sample the tutor is who talks most; when the two talk about equally long (under 1.5 times), the
  answer carries the flag `K10 who is the tutor` (in 1 of the 6 the guess was wrong, in the whole-lesson run as well).

The backend polls. Results stay in memory for `RESULT_TTL_H` hours (24), then are dropped.

## What it keeps

Nothing on disk past a job: the audio and work files live in one job folder, deleted when the job ends (and the
whole work folder is cleared at start). The presigned links are dropped once fetched. Names are removed by the
backend, as today; this service sees audio and raw words only.

## Settings

`TRANSCRIBER_TOKEN` (required), `WORKERS` (1), `THREADS` (4), `RESULT_TTL_H` (24), `SESSION_TTL_H` (6), `MAX_AUDIO_MB` (400, all of
a lesson's files and chunks together),
`ASR_HOME` (`/models`). In `docker-compose.yml`: 3 CPUs, `THREADS=3`, 6 GB cap, so the app backend can share
the server. One worker because a 1 h 41 min lesson peaks at 3.9 GB RAM and takes 283 s on
Vietnix Linux 4 (4 vCPU, 8 GB), 2026-12-12; two at once would pass 7.9 GB.

## Run

On the server, models at `/root/asr-test` (`src/3D-Speaker`, `gipformer`, `models/sherpa`, `silero_vad.onnx`),
modelscope cache at `/root/.cache/modelscope`, token in `./.env`:

    docker compose up -d --build

The port listens on `127.0.0.1:8090` until the backend's IP is known; then publish it and let `ufw` admit that IP
alone. Tests (no models needed): `python -m pytest transcriber/tests`.

`chain/` holds copies of `voiceprint.py`, `transcribe_turns.py` and `qc_transcript.py` from
`toptutor-main/10-knowledge/04-evaluation/98-notes/asr-test/` (2026-12-12); a change there is copied here.
