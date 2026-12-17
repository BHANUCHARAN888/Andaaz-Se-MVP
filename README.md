# Andaaz Se

Andaaz Se turns family cooking videos into beginner-friendly recipes while preserving the cook’s spoken phrases and visual cooking cues.

## Setup and run

Requires Node.js 20.19+ or 22.12+.

```sh
npm install
npm run dev
```

Open the local URL printed by Vite. To create and preview a production build:

```sh
npm run build
npm run preview
```

## Routes

- `/` — Home and sample recipe preview
- `/upload` — Select, preview, remove, or replace a video (up to 500 MB)
- `/context` — Optional dish and cook details and output language
- `/processing/:id` — Simulated five-stage demo progress
- `/recipes/:id` — Editable sample recipe with spoken and visual evidence
- `/saved` — Search and reopen locally saved recipes

## Demo limitations

Processing is local timed demo progress. It does not transcribe or inspect the selected video. Recipe steps, timestamps, transcript, quantities, and visual cues are sample data and are labeled accordingly. Selected videos stay in memory as browser object URLs and are unavailable after a refresh; saved recipe text and metadata persist in `localStorage`. Sample photos and fonts use remote URLs and may not appear offline.

## Future FastAPI integration

Replace `runDemoProcessing` in `src/services/processing.ts` with a client that sends the `ProcessingInput` (video file plus dish, cook, and language context), reports stage updates, and returns a typed recipe result. Connect that result to `RecipePage` and keep the existing sample-data labeling for mock fixtures. Keep video blobs and object URLs out of `localStorage`.
