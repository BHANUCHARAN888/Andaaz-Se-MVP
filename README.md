# Andaaz Se

Andaaz Se turns family cooking videos into beginner-friendly recipes while preserving spoken phrases and visual cooking cues. This workspace contains a React + TypeScript + Vite frontend and a separate FastAPI backend.

## Run locally on Windows PowerShell

Set up the backend in one terminal:

```powershell
cd backend
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload
```

Install FFmpeg/ffprobe and add them to `PATH` for local video preprocessing. The backend API and docs are at `http://127.0.0.1:8000` and `/docs`.

In a second terminal, from the repository root:

```powershell
npm install
Copy-Item .env.example .env
npm run dev
```

The frontend reads `VITE_API_BASE_URL` from `.env`; the default is `/api`. Vite proxies `/api` to `http://127.0.0.1:8000` during development. For another backend origin, set `VITE_API_BASE_URL` in `.env`.

## Routes

- `/` — Home and product explanation
- `/upload` — Select, preview, remove, replace and upload a video
- `/context` — Optional dish/cook details and output language
- `/processing/:id` — Backend preprocessing and recipe pipeline status
- `/recipes/:id` — Generated recipe, timestamped evidence and persisted edits
- `/saved` — Guest-scoped recipe search, open, refresh and delete

## Integration behavior and limitations

The frontend creates an anonymous guest record with the backend. Its opaque UUID is stored in browser storage as an association key, not as authentication. Upload metadata and the active job/context are held in session state; the video file and preview object URL remain in memory and are never written to browser storage. After a refresh, the app can resume from upload metadata/job state, while video playback is unavailable until a new video is selected.

Recipes, edits and saved recipe lists are persisted by the backend in its configured database. Video uploads and local preprocessing use the backend’s configured storage and FFmpeg tools. Transcription, visual analysis and recipe generation require the backend’s relevant AWS configuration and credentials. The frontend does not call AWS or fabricate successful analysis; unavailable backend/AWS stages are shown as errors with retry where supported. No live AWS-backed run is implied by this local setup.

## API integration points

`src/services/api.ts` centralizes the guest, capabilities, upload, job, pipeline, transcript, recipe edit/list/delete requests. To replace or extend backend behavior, preserve these typed response contracts or update that client alongside the FastAPI schemas. Recipe edits use the guest-scoped `PATCH /api/recipes/{recipe_id}` endpoint; pipeline context is persisted with the pipeline run and passed to recipe generation.
