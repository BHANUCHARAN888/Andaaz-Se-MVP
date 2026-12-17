# Andaaz Se backend — Phases 1–6

FastAPI backend for local video storage/preprocessing and optional Amazon Transcribe, Amazon Bedrock visual understanding, and Strands-based speech-action alignment and recipe generation. Phase 6 adds ordered pipeline orchestration and guest-scoped recipe retrieval.

## Windows PowerShell setup

```powershell
cd backend
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Install FFmpeg (which provides `ffmpeg` and `ffprobe`) using [FFmpeg for Windows](https://www.gyan.dev/ffmpeg/builds/) or `winget install Gyan.FFmpeg`; restart PowerShell afterward. OpenCV and Boto3 are installed by `requirements.txt`.

Run the API:

```powershell
uvicorn app.main:app --reload
```

Base URL is `http://127.0.0.1:8000/api`; interactive API docs are at `http://127.0.0.1:8000/docs`.

## Phase 2 upload and local preprocessing

`POST /api/uploads` accepts multipart `file` and optional opaque UUID `guest_id`. Supported types are MP4, MOV, and WebM. Maximum size defaults to 500 MiB (`MAX_UPLOAD_BYTES`). If omitted, an anonymous guest is created and its ID is returned. The local storage path is never returned by the API.

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/uploads -F "file=@C:\videos\halwa.mp4;type=video/mp4"
```

Create a local preprocessing job and poll it:

```powershell
$guest = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/guests -ContentType 'application/json' -Body '{}'
$upload = curl.exe -s -X POST http://127.0.0.1:8000/api/uploads -F "file=@C:\videos\halwa.mp4;type=video/mp4" -F "guest_id=$($guest.id)" | ConvertFrom-Json
$job = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/jobs -ContentType 'application/json' -Body (@{ upload_id = $upload.id; guest_id = $guest.id } | ConvertTo-Json)
Invoke-RestMethod "http://127.0.0.1:8000/api/jobs/$($job.id)?guest_id=$($guest.id)"
```

Wait until the job response has status `completed`. The API returns local preprocessing status, video metadata and sampled frame timestamps; private WAV and frame paths remain server-side. Phase 2 continues to work with all AWS settings unset.

## Phase 3: Amazon Transcribe

### AWS setup

Phase 3 uses Amazon S3 and Amazon Transcribe in the **same AWS region**. Configure a bucket in the region set by `AWS_REGION`; Transcribe batch input must be in S3. The same region is used to construct both Boto3 clients. Ensure IAM/bucket permissions allow the application to upload audio, Transcribe to read that audio and write transcript output, and the application to read the transcript output. The runtime identity needs `transcribe:StartTranscriptionJob` and `transcribe:GetTranscriptionJob`, plus appropriately prefix-scoped S3 `PutObject`/`GetObject` access. See AWS [batch job permissions](https://docs.aws.amazon.com/transcribe/latest/dg/security_iam_id-based-policy-examples.html) and [Transcribe S3 input/output requirements](https://docs.aws.amazon.com/transcribe/latest/dg/how-input.html).

Create/configure credentials locally using AWS CLI; no credentials belong in `.env` or source code:

```powershell
aws configure --profile andaaz-dev
$env:AWS_PROFILE = 'andaaz-dev'
```

Boto3 uses the standard AWS credential provider chain, including `AWS_PROFILE`, environment credentials, or an attached IAM role. Create an S3 bucket (bucket names must be globally unique). Example for Mumbai (`ap-south-1`):

```powershell
$bucket = 'andaaz-se-your-unique-suffix'
aws s3api create-bucket --bucket $bucket --region ap-south-1 --create-bucket-configuration LocationConstraint=ap-south-1
```

Configure these values in your local `.env` (the committed `.env.example` contains placeholders):

| Variable | Purpose |
| --- | --- |
| `AWS_REGION` | Region for both S3 and Transcribe clients |
| `AWS_S3_BUCKET` | Bucket for extracted WAV inputs and transcript JSON outputs |
| `AWS_TRANSCRIBE_LANGUAGE_MODE` | `explicit`, `identify`, or `identify_multiple` |
| `AWS_TRANSCRIBE_LANGUAGE_OPTIONS` | Comma-separated allowlist; default `en-IN,hi-IN,te-IN` |
| `AWS_TRANSCRIBE_LANGUAGE_CODE` | Optional required default for `explicit` mode |
| `AWS_TRANSCRIBE_POLL_INTERVAL_SECONDS` | Background polling delay, default 5 |
| `AWS_TRANSCRIBE_TIMEOUT_SECONDS` | Job timeout, default 10800 |

Supported project language codes are Indian English (`en-IN`), US English (`en-US`), Hindi (`hi-IN`), and Telugu (`te-IN`). These are validated against the supported batch transcription language set. Amazon Transcribe documents `IdentifyLanguage` for media with one language and `IdentifyMultipleLanguages` for multilingual media; multiple identification can identify supported language changes, but it does not guarantee correct code-switch transcription. Choose `explicit` with `language_code` when the language is known. The selected mode and options are sent as documented by AWS; unsupported codes or invalid mode/options are rejected before AWS work begins. See AWS [batch language identification](https://docs.aws.amazon.com/transcribe/latest/dg/lang-id-batch.html), [supported languages](https://docs.aws.amazon.com/transcribe/latest/dg/supported-languages.html), and [StartTranscriptionJob](https://docs.aws.amazon.com/transcribe/latest/APIReference/API_StartTranscriptionJob.html).

### Trigger and inspect transcription

After local preprocessing reports `completed` and has an extracted WAV, start transcription:

```powershell
$transcription = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/jobs/$($job.id)/transcription" -ContentType 'application/json' -Body '{}'
```

Explicitly select a supported language when appropriate:

```powershell
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/jobs/$($job.id)/transcription" -ContentType 'application/json' -Body '{"language_code":"hi-IN"}'
```

Poll the transcript endpoint until `status` is `completed` or `failed`:

```powershell
Invoke-RestMethod "http://127.0.0.1:8000/api/jobs/$($job.id)/transcription"
```

A duplicate start request returns the existing transcription record and does not submit another AWS job. To explicitly retry a failed transcription, send `{"retry":true}` to the same POST endpoint. Each retry receives a unique Amazon Transcribe job name and unique S3 object keys. A request with no AWS configuration returns a clear `503`; it does not affect Phase 2 preprocessing.

### Transcript response

The transcript response contains actual Transcribe output: `text`, timestamped `segments` (one token per timed speech item, with start/end seconds and confidence when returned), `detected_languages`, `aws_job_id`, `status`, and `error_details`. Punctuation is attached to its preceding token. The transcript is neither paraphrased nor summarized. AWS output is stored in SQLite; audio and AWS transcript objects are retained in their respective configured storage locations.


## Phase 4: Amazon Bedrock visual understanding

Phase 4 analyzes the timestamped JPEG frames already recorded by Phase 2. It does not open the source video again, align visual observations to speech, or generate recipe instructions. Each observation is grounded to one original frame timestamp and path.

### Model choice, region, and image request

The configured default/recommended model ID is `apac.amazon.nova-lite-v1:0` (Amazon Nova Lite). Nova Lite supports image input and the Bedrock Converse API. AWS currently lists the APAC inference profile as available from `ap-south-1` (Mumbai) with geo cross-region support; Nova Lite is not listed for in-region inference there. This profile can route within APAC. If data must stay within a specific AWS Region, select a model/profile that AWS currently lists for in-region inference in that Region instead. Do not rely on an unverified model ID. Check AWS [Nova Lite regional availability](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-lite.html) and [regional model compatibility](https://docs.aws.amazon.com/bedrock/latest/userguide/models-region-compatibility.html) for the configured region.

The service uses `bedrock-runtime.converse` with one JPEG image byte block per request; it does not send direct video input or upload frames to S3. The source Phase 2 frame is preserved unchanged. A temporary analysis copy is resized to at most 1280 pixels on the longest side and JPEG-encoded under the default 4 MiB per-image budget. Nova supports image formats including JPEG and PNG, and the Nova v1 multimodal request total is limited to 25 MB; this implementation sends one small image per call. See AWS [Converse image inputs](https://docs.aws.amazon.com/bedrock/latest/userguide/conversation-inference.html) and [Nova image understanding](https://docs.aws.amazon.com/nova/latest/userguide/modalities-image.html).

Nova Lite does not provide native structured-output enforcement. The request asks for JSON and the backend validates each response against a strict Pydantic schema; malformed responses fail the analysis and can be retried. The prompt instructs the model to report visible evidence only, mark uncertainty, and avoid quantities, temperature, cooking time, unseen actions, hidden ingredients, or recipe steps. Model confidence is optional and should be treated as an uncalibrated estimate when present.

### Configuration and permissions

`AWS_REGION` is shared with Phase 3 and is required for the Bedrock Runtime client. The committed `.env.example` includes these Phase 4 settings:

| Variable | Purpose | Default |
| --- | --- | --- |
| `AWS_BEDROCK_MODEL_ID` | Exact model or inference-profile ID; no automatic model fallback | `apac.amazon.nova-lite-v1:0` |
| `AWS_BEDROCK_MAX_FRAMES` | Upper limit per job; evenly samples the remaining unique frames | `12` |
| `AWS_BEDROCK_MAX_IMAGE_BYTES` | Maximum resized JPEG bytes in each request | `4194304` |
| `AWS_BEDROCK_MAX_IMAGE_DIMENSION` | Longest side of the analysis copy | `1280` |
| `AWS_BEDROCK_MIN_FRAME_GAP_SECONDS` | Skip frames closer than this interval | `1` |
| `AWS_BEDROCK_DUPLICATE_THRESHOLD` | Similarity threshold used to skip near-identical frames | `0.012` |

Boto3 uses the standard AWS credential provider chain from Phase 3. For `Converse`, the runtime principal needs `bedrock:InvokeModel`. Because the recommended model ID is a cross-region inference profile, scope permission to that profile and its underlying foundation model resources as described in AWS [inference profile prerequisites](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-prereq.html). The AWS account/role must also be allowed to use Nova Lite in the source region; see [model access prerequisites](https://docs.aws.amazon.com/bedrock/latest/userguide/model-access.html). Access denied, unavailable model, or invalid model/region errors are persisted on the analysis instead of silently switching models.

### API

After `GET /api/jobs/{job_id}` reports `completed` and its result contains sampled frames:

```powershell
$analysis = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/jobs/$($job.id)/visual-analysis" -ContentType 'application/json' -Body '{}'
Invoke-RestMethod "http://127.0.0.1:8000/api/jobs/$($job.id)/visual-analysis"
```

The POST queues background work and returns the visual-analysis record. The GET returns `queued`, `processing`, `completed`, or `failed` status, model ID, persisted observations, timestamps, frame references, and error details. To explicitly retry a failed run, POST `{"retry":true}`. Duplicate submissions return the existing analysis without another model request. A job needs successful Phase 2 preprocessing and at least one valid sampled frame. Phase 2 and Phase 3 do not require Bedrock settings and remain independent of Bedrock availability.

### Tests and real AWS analysis

Run all backend tests with `python -m pytest -q`. Bedrock is mocked in automated tests; tests do not need AWS credentials and incur no Bedrock charges.

For a real run, configure AWS credentials, `AWS_REGION`, `AWS_BEDROCK_MODEL_ID`, region/model access, and the IAM permissions above, then upload a short cooking video, create a Phase 2 job, wait for `completed`, and call the visual-analysis POST endpoint. Real inference incurs charges. The worker makes one Converse invocation per selected frame (up to 12 by default), so increasing the frame limit raises the number of billable calls and latency. Check the current [Amazon Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) before running it; charge depends on model and input/output tokens. Using `apac.amazon.nova-lite-v1:0` from Mumbai can route inference across APAC Regions, so confirm the profile's current regional behavior meets your data-handling requirements. No real Bedrock request was run during this implementation.

## Local storage and settings

- Uploaded videos: `storage/uploads/`
- Extracted WAV audio: `storage/audio/`
- Sampled frames: `storage/frames/{job_id}/`
- AWS input/output: configured S3 bucket under `audio/` and `transcripts/`
- SQLite: `andaaz_se.db`

Other Phase 2 settings include `UPLOAD_DIR`, `AUDIO_DIR`, `FRAMES_DIR`, `FFMPEG_PATH`, `FFPROBE_PATH`, `FRAME_INTERVAL_SECONDS`, `MAX_SAMPLED_FRAMES`, and `MAX_UPLOAD_BYTES`. Startup creates the new transcript table without dropping or rewriting existing Phase 1/2 data.

## Tests

```powershell
python -m pytest -q
```

AWS clients are mocked in tests; test runs require neither AWS credentials nor real AWS calls or charges. FFmpeg/ffprobe are also mocked for deterministic service tests.

## Real AWS test

After installing/configuring AWS CLI credentials, creating the same-region bucket, setting local `.env`, and granting the required narrowly scoped IAM/bucket access, start the backend and run the upload → local job → transcription API flow above with a short speech video. This makes real S3 uploads and may incur S3 storage and Amazon Transcribe usage charges. Poll the transcription endpoint and verify transcript timestamps and detected languages. No real AWS transcription was run as part of this code change.

## Phase 5: Strands speech-action alignment and recipe generation

Phase 5 uses one Strands Agents SDK Python agent backed by Amazon Bedrock to align already-persisted timestamped transcript segments with completed frame observations and return a validated Pydantic recipe draft. It does not inspect video directly, call AWS at application startup, or synthesize missing evidence. The agent can only run when both Phase 3 transcription and Phase 4 visual analysis have completed.

### Configuration and AWS setup

Install the project dependencies (including `strands-agents`) in the backend virtual environment, configure AWS credentials with the standard AWS SDK provider chain, then configure `AWS_REGION` and a Bedrock model/profile ID available to that region. `AWS_RECIPE_MODEL_ID` optionally selects the recipe agent model and defaults to `AWS_BEDROCK_MODEL_ID` (Nova Lite). The role needs `bedrock:InvokeModel` access to the configured model/profile and its foundation model resources. No AWS credentials belong in `.env` or source code. The same region/account model access requirements as Phase 4 apply.

### Generate and inspect

Only start after preprocessing, transcription, and visual analysis report `completed`:

```powershell
$generation = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/jobs/$($job.id)/recipe-generation?guest_id=$($guest.id)" -ContentType 'application/json' -Body '{}'
Invoke-RestMethod "http://127.0.0.1:8000/api/jobs/$($job.id)/recipe-generation?guest_id=$($guest.id)"
```

The POST queues a background run and persists `queued`, `processing`, `completed`, or `failed`. GET returns generation status and, on success, the persisted recipe, ordered steps, and evidence. Duplicate POSTs return the existing generation; only a failed run can be retried with `{"retry":true}`. Transcript/visual prerequisites and Bedrock region configuration are checked before queueing.

### Grounding and limits

The Pydantic agent output requires ordered steps and explicit evidence references (`speech:N` and `visual:N`). The backend rejects unknown or duplicate references and persists exact source phrases, observation text, timestamps, evidence types, confidence values, and source IDs. Ingredient names absent from their cited evidence cause safe generation failure. A quantity is kept only when the exact quantity phrase occurs in cited evidence; unsupported or missing quantities are saved as `Ask the cook`. This cannot guarantee that every natural-language instruction is semantically entailed by its sources: review generated steps, especially where speech and visuals conflict. The model's confidence is an uncalibrated estimate. Failed/malformed output is persisted and can be retried.

Recipe ingredients and step evidence fields were added additively to the existing SQLite schema; no tables or data are dropped. The new `recipe_generations` table records run status. API schema: `app/schemas/recipe_generation.py`; replaceable agent invocation: `app/agents/recipe_agent.py`; evidence checks/materialization: `app/services/recipe_generation_service.py`; worker: `app/workers/recipe_generation.py`.

### Tests

Run the full suite from `backend` with:

```powershell
python -m pytest -q
```

Tests mock the Strands agent and do not call Bedrock or require AWS credentials. A real run requires valid Bedrock access and may incur model charges. Strands structured output uses a Pydantic model schema; if the selected Bedrock model does not support its tool-based structured output, the generation is recorded as failed and can be retried with a compatible model.

## Phase 6: end-to-end orchestration and frontend API

### Architecture and lifecycle

`app/api/routes/` contains thin FastAPI handlers; `app/services/` handles media, AWS request preparation and evidence validation; `app/workers/` runs local media and downstream jobs in a small in-process `ThreadPoolExecutor`. SQLAlchemy models in `app/models/` persist guests, uploads, jobs, transcripts, visual analyses, pipeline runs, generated recipes, ordered steps, and evidence. Schemas in `app/schemas/` define the public payloads. SQLite tables are created at local development startup and legacy schema additions are applied without dropping existing rows. Missing public guest UUIDs on older guest records are backfilled additively.

The one-call pipeline is:

1. `POST /api/guests` returns a stable opaque guest UUID. Keep it in the frontend and send it with later requests.
2. `POST /api/uploads` stores the multipart video and associates it with that guest.
3. `POST /api/jobs` creates or returns the existing job for that upload. Local preprocessing extracts audio and samples timestamped frames.
4. `POST /api/jobs/{job_id}/pipeline` queues transcription, visual analysis, then recipe generation, in that order.
5. Poll `GET /api/jobs/{job_id}/pipeline?guest_id=...`. On completion it returns `recipe_id`; fetch the actual recipe using the guest-scoped recipe API.

The pipeline reuses completed stage results. It stops and records `failed_stage` on the first failed stage. Retry a failed pipeline by POSTing `{"guest_id":"...","retry":true}`; previously completed stages are skipped. Existing individual stage endpoints remain available for debugging and use outside an active pipeline, with their own failed-run retry flags. Individual stage requests conflict while orchestration is active.

### Endpoint reference

All paths below are prefixed by `/api`. Validation errors use FastAPI's `422` response; missing records or records outside the guest scope return `404`; prerequisite/state conflicts return `409`; missing AWS configuration returns `503`.

| Method and path | Purpose |
| --- | --- |
| `GET /` and `GET /health` | API metadata and health |
| `POST /guests` / `GET /guests/{guest_id}` | Create or validate a guest UUID |
| `POST /uploads` | Multipart video upload; optional form field `guest_id` |
| `POST /jobs` / `GET /jobs/{job_id}` | Create/idempotently return and poll preprocessing; optional guest UUID query on GET |
| `POST /jobs/{job_id}/retry` | Retry failed local preprocessing; JSON body requires `guest_id` |
| `POST`, `GET /jobs/{job_id}/transcription` | Queue/poll transcription; POST body `{"retry":true}` retries a failure |
| `POST`, `GET /jobs/{job_id}/visual-analysis` | Queue/poll visual analysis; POST body `{"retry":true}` retries a failure |
| `POST`, `GET /jobs/{job_id}/recipe-generation` | Queue/poll recipe generation; both require `guest_id` query; POST may include `{"retry":true}` |
| `POST`, `GET /jobs/{job_id}/pipeline` | Start/poll complete pipeline; POST body requires `guest_id`; GET requires `guest_id` query |
| `GET /recipes?guest_id=...` | List guest-owned recipes (`limit` 1–100, `offset` >= 0) |
| `GET /recipes/{recipe_id}?guest_id=...` | Retrieve recipe, ingredients, ordered steps and evidence |
| `DELETE /recipes/{recipe_id}?guest_id=...` | Delete only a recipe owned by that guest; returns `204` |

The upload response includes its guest UUID and metadata, but no local storage path. Job responses include video metadata and frame timestamps, with local audio/frame paths removed. Visual-analysis responses likewise omit frame paths. Recipe responses include spoken/visual evidence, timestamps, source references, confidence and uncertainty fields.

### Guest ID workflow and privacy boundary

Guest UUIDs are generated by the server and persisted in `guests.public_id`; internal integer primary/foreign keys remain private and existing associations are preserved. If no guest is sent with a video upload, the API creates a guest and returns the UUID. Store the UUID in the frontend and send it on subsequent uploads, job creation, pipeline requests and saved-recipe requests. The backend checks that the guest exists and that the upload, job, or recipe belongs to it. Invalid UUIDs are rejected and another guest's recipe is indistinguishable from a missing recipe.

There is no login or server-side authentication. Treat the opaque UUID as a bearer capability: store it safely in the client and do not share it. This prevents easy ID enumeration but does not provide account recovery or identity verification.

### Example frontend requests

```javascript
const guest = await fetch("http://127.0.0.1:8000/api/guests", {
  method: "POST", headers: { "Content-Type": "application/json" }, body: "{}"
}).then((r) => r.json());

const form = new FormData();
form.append("file", videoFile);
form.append("guest_id", guest.id);
const upload = await fetch("http://127.0.0.1:8000/api/uploads", { method: "POST", body: form }).then((r) => r.json());

const job = await fetch("http://127.0.0.1:8000/api/jobs", {
  method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ upload_id: upload.id, guest_id: guest.id })
}).then((r) => r.json());

const pipeline = await fetch(`http://127.0.0.1:8000/api/jobs/${job.id}/pipeline`, {
  method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ guest_id: guest.id })
}).then((r) => r.json());
// Poll GET /api/jobs/{job.id}/pipeline?guest_id={guest.id}; when complete:
const recipes = await fetch(`http://127.0.0.1:8000/api/recipes?guest_id=${guest.id}`).then((r) => r.json());
```

CORS origins come from `CORS_ORIGINS` (defaults to the Vite localhost origins). Upload limits, SQLite URL, storage directories, AWS region/bucket/model, Transcribe polling, frame sampling, and Bedrock frame limits are controlled by `.env.example` settings. Copy `.env.example` to `.env` for local configuration; never place AWS credentials in it. Use the AWS CLI/profile credential chain described in Phases 3–5. A full pipeline needs `AWS_REGION`, `AWS_S3_BUCKET`, valid Transcribe permissions, enabled Bedrock model access, and `bedrock:InvokeModel` permission. Local preprocessing alone still works without AWS settings.

### Reliability limits

The local thread pool is intentionally simple and in-process. Work is not distributed across server instances, and process termination stops in-flight work. On a subsequent development startup, persisted queued/in-progress records are marked failed with a recoverable message; retry the stage or pipeline. Graceful shutdown waits for running workers, so an active Transcribe poll can delay shutdown up to `AWS_TRANSCRIBE_TIMEOUT_SECONDS`. Use one backend process for local development; a durable queue would be needed for multi-instance deployment. Recipe evidence references make source traceable but cannot guarantee semantic correctness; review generated instructions, especially where speech and visuals conflict.

### Phase 6 tests

Run all tests from `backend`:

```powershell
python -m pytest -q
```

Tests mock Transcribe, Bedrock, Strands, and worker scheduling. They cover pipeline ordering, stage failures and retries, duplicate suppression, guest ownership/isolation, recipe retrieval/deletion and database persistence. No AWS credentials are needed for tests, and no billable AWS requests are made.
