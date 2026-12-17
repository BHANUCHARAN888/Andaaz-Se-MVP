# Andaaz Se backend (Phase 2)

Local FastAPI backend for storing cooking videos and preparing local media. This phase does **not** transcribe speech, analyze frames with AI, or generate recipes.

## Setup (Windows PowerShell)

```powershell
cd backend
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Install FFmpeg (includes `ffmpeg` and `ffprobe`) using [FFmpeg for Windows](https://www.gyan.dev/ffmpeg/builds/) or `winget install Gyan.FFmpeg`. Restart PowerShell after installation so the PATH update is visible. Set `FFMPEG_PATH` and `FFPROBE_PATH` in `.env` if the executables are not on PATH. OpenCV is installed through requirements.

Set `DATABASE_URL` if needed. Uploads are limited to 500 MiB by default (`MAX_UPLOAD_BYTES`); configure upload/audio/frame directories, sampling interval and cap in `.env` as needed.

## Run

```powershell
uvicorn app.main:app --reload
```

API base URL: `http://127.0.0.1:8000/api`. Swagger UI: `http://127.0.0.1:8000/docs`.

## Upload API

`POST /api/uploads` accepts `multipart/form-data`, field `file` and optional integer `guest_id`. Omitting guest ID creates an anonymous local guest. Supported extension/MIME pairs: `.mp4` + `video/mp4`, `.mov` + `video/quicktime` (also `video/x-quicktime` or `video/mp4`), and `.webm` + `video/webm`. File signatures are checked; maximum size is configurable.

PowerShell example:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/uploads -F "file=@C:ideos\halwa.mp4;type=video/mp4"
```

Returns upload ID and saved metadata (`filename`, MIME type, byte size, guest ID, status and timestamps). The server gives the stored media a UUID filename; the supplied filename is retained as metadata.

## Job API

Create local preprocessing job:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/jobs -H "Content-Type: application/json" -d '{"upload_id":"<upload-id>"}'
```

Poll `GET /api/jobs/{job_id}`. Statuses: `queued`, `extracting_audio`, `sampling_frames`, `ready_for_transcription`, `completed`, `failed` (and initial `uploaded` is an available state). A completed result explicitly reports preprocessing only. It contains ffprobe metadata, an optional 16 kHz mono PCM WAV path, and sampled frame paths/timestamps. A failed job persists its error and can be recovered by creating another job for the upload. No AI processing is implied.

## Local storage

- Videos: `backend/storage/uploads/`
- Extracted WAV: `backend/storage/audio/`
- Sampled JPEG frames, capped at 120 by default: `backend/storage/frames/{job_id}/`
- SQLite: `backend/andaaz_se.db`

Paths and limits can be configured with environment variables in `.env`. Existing Phase 1 SQLite data is retained; startup applies additive SQLite columns for frame metadata and job results.

## Tests

```powershell
python -m pytest -q
```

FFmpeg and ffprobe-backed metadata/extraction require those executables on PATH. Tests mock subprocess tools and OpenCV for small deterministic fixtures.

## Later FastAPI integration point

`app/workers/preprocessing.py` dispatches local preprocessing and persists job state. `app/services/video_service.py`, `audio_service.py`, and `frame_service.py` isolate media tasks. A future API/worker implementation can replace this executor/service boundary with an external worker and add transcription/recipe stages without changing the upload persistence contract.
