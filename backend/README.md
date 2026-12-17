# Andaaz Se backend — Phases 1–3

FastAPI backend for local video storage/preprocessing and optional Amazon Transcribe batch transcription. Phase 3 stores actual returned transcript text and word timestamps. It does not implement vision analysis, recipe generation, Strands Agents, or frontend integration.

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

`POST /api/uploads` accepts multipart `file` and optional `guest_id`. Supported types are MP4, MOV, and WebM. Maximum size defaults to 500 MiB (`MAX_UPLOAD_BYTES`). A missing guest ID creates a local anonymous guest. Example:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/uploads -F "file=@C:\videos\halwa.mp4;type=video/mp4"
```

Create a local preprocessing job and poll it:

```powershell
$upload = curl.exe -s -X POST http://127.0.0.1:8000/api/uploads -F "file=@C:\videos\halwa.mp4;type=video/mp4" | ConvertFrom-Json
$job = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/jobs -ContentType 'application/json' -Body (@{ upload_id = $upload.id } | ConvertTo-Json)
Invoke-RestMethod "http://127.0.0.1:8000/api/jobs/$($job.id)"
```

Wait until the job response has status `completed`. The local job result includes the extracted WAV path (if the video contains audio) and sampled frame timestamps. Phase 2 continues to work with all AWS settings unset.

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
