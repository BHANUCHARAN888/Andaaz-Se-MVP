# Andaaz Se

> **Keep the little details that make a family recipe feel like home.**

Andaaz Se is an experimental cooking-video project. Its goal is to turn family cooking videos and spoken instructions into beginner-friendly recipes while preserving meaningful visual and contextual cooking cues.

## The problem

Family recipes are often taught by watching and listening: a hand pauses, an ingredient is added “a little at a time,” and an instruction may never be written down. Those details are easy to lose when recipes are reduced to a list of ingredients and measurements.

## The solution

Andaaz Se provides two different journeys:

- **Presentation demo:** a short, browser-only walkthrough that shows the product idea. It uses a clearly labeled sample transcript, simulates the four processing stages, and saves the presenter’s edited text in browser-local storage. It does not transcribe or analyze the selected video.
- **Real processing (experimental):** a React frontend and FastAPI backend with video upload, preprocessing, configurable transcription and visual-analysis providers, evidence-grounded recipe generation, and guest-scoped recipe persistence. Provider availability and successful live AWS processing are not guaranteed.

## Key features

- Local selection and preview of MP4, MOV, and WebM videos.
- A presentation flow with four simulated stages, transcript review, editing, and a saved browser-local result.
- A separate experimental backend flow for video upload and processing.
- Manual transcript entry as an alternative to automatic speech recognition.
- Optional transcription providers: Faster-Whisper, Groq Whisper, Amazon Transcribe, and demo output.
- Optional visual providers: frame-only sampling, Ollama, Amazon Bedrock, and demo output. Frame-only mode records sampled frames and timestamps; it does not identify ingredients or cooking actions.
- Optional recipe providers: deterministic `grounded_local`, Strands with Amazon Bedrock, and demo output.
- Evidence validation, recipe persistence, guest-scoped recipe retrieval, and editing.
- Local or S3-backed storage adapters for original videos and derived audio/frame artifacts.
- Database-backed work items for queued processing, leases, and bounded retries.

## Presentation demo walkthrough

1. Open the home page and choose **Upload cooking video**.
2. Select a local cooking video and choose **Begin demo**.
3. Watch the four simulated stages complete in about eleven seconds.
4. Review and edit the sample cooking transcript.
5. Save it, then open the saved result from the confirmation screen or **Saved recipes**.

The video remains in the browser for this walkthrough. The sample transcript is not extracted from the video, and the simulated stages do not represent AI inference, visual understanding, or a backend job. The edited demo result is stored in this browser only; a new demo save replaces the previous demo result in that browser.

## Architecture

```mermaid
flowchart LR
  subgraph Browser[Browser]
    Home[Home page]
    Demo[Presentation demo]
    LocalSave[Browser-local saved demo result]
    RealUI[Real processing experimental UI]
    Home --> Demo
    Demo --> Sim[Four simulated stages]
    Sim --> Review[Sample transcript review and edit]
    Review --> LocalSave
    Home --> RealUI
  end

  RealUI -->|Vite /api proxy| API[FastAPI API]
  API --> Upload[Upload validation and storage adapter]
  Upload -->|STORAGE_PROVIDER=local| LocalVideo[Local video directory]
  Upload -->|STORAGE_PROVIDER=s3| S3Video[Private S3 video object]
  Upload --> DB[(SQLite or PostgreSQL)]
  API --> Queue[Durable work items]
  Queue --> Workers[Bounded background workers]
  Workers --> Prep[FFmpeg audio extraction and OpenCV frame sampling]
  Prep --> Derived{DERIVED_STORAGE_PROVIDER}
  Derived --> LocalArtifacts[Local audio and frame artifacts]
  Derived --> S3Artifacts[S3 audio and frame artifacts]
  Prep --> ASR[Manual transcript, Faster-Whisper, Groq Whisper, Amazon Transcribe, or demo]
  Prep --> Vision[Frames-only, Ollama, Bedrock, or demo]
  ASR --> Recipe[Grounded-local, Strands with Bedrock, or demo]
  Vision --> Recipe
  Recipe --> Validate[Evidence validation and recipe persistence]
  Validate --> DB
  DB --> RealUI
```

## AWS integration

The backend contains an S3 adapter for original video uploads. When `STORAGE_PROVIDER=s3`, the upload route uses Boto3 to upload the file to the configured bucket under a generated `videos/` key and stores the provider, bucket, and object key with the upload metadata. The adapter does not set a public ACL or create a public URL. Boto3 uses its standard credential provider chain; credentials should be supplied by the developer’s environment, profile, or runtime role, never committed to this repository.

Derived audio and frame storage can be selected separately with `DERIVED_STORAGE_PROVIDER=local|s3`. Amazon Transcribe, Bedrock visual analysis, and Strands recipe generation are also present as optional backend integrations.

**Live status:** S3 upload support is implemented in code, but a successful live upload to the configured bucket has not been verified. Live Transcribe, Bedrock, Strands, derived-media S3, and complete AWS-backed pipeline execution are also not claimed as verified. A previous isolated Nova Lite vision request returned a Bedrock `ValidationException`; its cause remains unresolved. The default storage provider is local.

## Technology stack

- **Frontend:** React, TypeScript, Vite, React Router, and Lucide icons.
- **Backend:** Python, FastAPI, SQLAlchemy, and Pydantic.
- **Media:** FFmpeg/ffprobe and OpenCV.
- **Storage:** local filesystem or Amazon S3 through Boto3.
- **Data:** SQLite for local development; PostgreSQL URL and Alembic migration support are included. Live PostgreSQL integration has not been verified.
- **Optional AI integrations:** Faster-Whisper, Groq Whisper, Ollama, Amazon Transcribe, Amazon Bedrock, and Strands Agents.

## Local setup

### Run the presentation demo

The presentation demo needs the frontend only. It does not require the FastAPI server, AWS credentials, Ollama, or a transcription model.

Prerequisites: Node.js and npm compatible with the Vite version declared in `package-lock.json`.

```powershell
Set-Location C:\path\to\Andaaz-se-MVP
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
npm ci
npm run dev
```

Open `http://localhost:5173`. The root `.env.example` sets `VITE_API_BASE_URL=/api`; Vite proxies that path to `http://127.0.0.1:8000` for the experimental backend flow. The presentation demo itself stays in the browser.

### Run the experimental backend

Prerequisites: a Python installation compatible with the pinned package ranges, FFmpeg with `ffmpeg` and `ffprobe` on `PATH`, and the frontend prerequisites above.

```powershell
Set-Location C:\path\to\Andaaz-se-MVP\backend
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
uvicorn app.main:app --reload
```

The API is served at `http://127.0.0.1:8000/api`; interactive docs are at `http://127.0.0.1:8000/docs`. The sample backend configuration defaults to development and SQLite. Development startup retains SQLite initialization behavior; production startup checks the required schema without applying migrations. For production, an operator must set `DATABASE_URL` explicitly and apply reviewed Alembic migrations manually. See [`backend/DATABASE_MIGRATIONS.md`](backend/DATABASE_MIGRATIONS.md).

The real processing page is labeled **Real processing (experimental)**. It uploads through the backend and can fail when a selected provider, model, credential, or service is unavailable. Use manual transcript mode when automatic transcription is not suitable.

## Environment configuration

Copy the relevant example file and keep local `.env` files out of source control. Backend settings load the backend `.env` first, then process environment variables; process variables take precedence. The frontend reads `VITE_API_BASE_URL` from the repository-root `.env` at build/dev-server startup.

| Variable | Purpose |
| --- | --- |
| `ENVIRONMENT` | Backend startup mode (`development` or `production`). |
| `DATABASE_URL` | Database URL; local default is SQLite at `./andaaz_se.db` from the backend working directory. |
| `API_PREFIX`, `CORS_ORIGINS` | API route prefix and allowed browser origins. |
| `MAX_UPLOAD_BYTES` | Video upload limit; default is 500 MiB. |
| `STORAGE_PROVIDER` | Original-video storage: `local` (default) or `s3`. |
| `DERIVED_STORAGE_PROVIDER` | Extracted audio/frame storage: `local` (default) or `s3`. |
| `UPLOAD_DIR`, `AUDIO_DIR`, `FRAMES_DIR` | Local storage directories. |
| `AWS_REGION`, `AWS_S3_BUCKET` | Region and bucket used by S3-backed storage and the AWS integrations. |
| `LOCAL_DEMO_MODE` | Selects defaults when individual AI provider settings are not set. It does not enable the browser presentation demo; that demo has its own frontend route. |
| `TRANSCRIPTION_PROVIDER` | `faster_whisper`, `groq_whisper`, `aws_transcribe`, or `demo`; manual transcript mode bypasses ASR. |
| `VISUAL_ANALYSIS_PROVIDER` | `frames_only`, `ollama`, `aws_bedrock`, or `demo`. |
| `RECIPE_GENERATION_PROVIDER` | `grounded_local`, `aws_strands`, or `demo`. |
| `WHISPER_*`, `OLLAMA_*`, `AWS_TRANSCRIBE_*`, `AWS_BEDROCK_*`, `AWS_RECIPE_MODEL_ID` | Provider-specific model and runtime settings. Review `backend/.env.example` and the code before enabling a provider. |
| `GROQ_API_KEY` | Secret required only when `TRANSCRIPTION_PROVIDER=groq_whisper`; provide through the process environment or a secret manager. |
| `DURABLE_WORKER_COUNT` | Background worker count, bounded from 1 to 8. |
| `VITE_API_BASE_URL` | Frontend API base URL; defaults to `/api`. |

With `LOCAL_DEMO_MODE=false` and no explicit provider selections, backend AI defaults resolve to AWS providers. With `LOCAL_DEMO_MODE=true`, defaults resolve to Faster-Whisper, Ollama, and demo recipe generation. Set provider values explicitly when a specific local or AWS path is intended. `frames_only` samples frames but makes no semantic claims about them.

## Repository structure

```text
.
├── backend/
│   ├── app/                 # FastAPI routes, models, services, and workers
│   ├── migrations/          # Alembic revisions
│   ├── tests/               # Backend tests
│   ├── requirements.txt
│   └── .env.example
├── src/
│   ├── components/          # Shared UI
│   ├── context/             # Browser session and demo state
│   ├── pages/               # Main, experimental, and presentation-demo routes
│   └── services/            # API client and frontend flow logic
├── tests/                   # Frontend Node test suite
├── .env.example             # Vite configuration example
├── package.json
└── vite.config.ts
```

## Tests

The repository contains backend pytest tests and frontend Node tests. Run them from their respective directories:

```powershell
# Frontend, from the repository root
node --test tests/*.test.mjs
npm run build

# Backend, from the backend directory with its virtual environment active
python -m pytest
```

These commands are provided for local verification; this README does not claim a fresh test run or live-service verification.

## Current limitations and future scope

- The browser presentation demo is a simulation with sample transcript content. It is not evidence that video transcription or visual analysis occurred.
- The experimental backend depends on local media tools and whichever providers are configured. Faster-Whisper performance depends on the host’s available memory and model cache; Ollama requires a running local service and model.
- S3, Amazon Transcribe, Bedrock, Strands, and PostgreSQL are not represented as successfully live-tested here. S3 upload verification is pending.
- There is no public deployment URL or hosted demo link in this README.
- Before a public deployment, verify storage permissions and privacy, production database migrations, worker behavior, upload limits, provider credentials, and operational logging in an isolated staging environment.

## AWS Winter Hacks submission context

Andaaz Se is presented as an experimental project exploring how video, spoken instructions, and contextual cooking cues can help preserve family recipes. Its presentation demo is available without AWS services and is explicitly simulated. The backend contains an Amazon S3 integration for original-video storage, but live S3 upload verification is pending; no successful AWS-backed end-to-end run or public deployment is claimed.
