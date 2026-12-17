export const processingStages = [
  'Preparing video',
  'Transcribing speech',
  'Inspecting cooking frames',
  'Aligning speech and actions',
  'Generating recipe',
] as const
export interface ProcessingInput { video: File; dishName: string; cookName: string; language: string }

/** Local demo adapter. Replace this function with a FastAPI client when one exists. */
export async function runDemoProcessing(input: ProcessingInput, onStage: (stage: number) => void, signal: AbortSignal) {
  // Keep the same input shape a future API adapter can upload and analyze.
  void input
  for (let index = 0; index < processingStages.length; index += 1) {
    if (signal.aborted) throw new DOMException('Processing cancelled', 'AbortError')
    onStage(index)
    await new Promise<void>((resolve, reject) => {
      const timer = window.setTimeout(resolve, 650)
      signal.addEventListener('abort', () => { window.clearTimeout(timer); reject(new DOMException('Processing cancelled', 'AbortError')) }, { once: true })
    })
  }
}
