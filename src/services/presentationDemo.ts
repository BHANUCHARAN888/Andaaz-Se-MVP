export const PRESENTATION_DEMO_KEY = 'andaaz-se:presentation-demo-result'
export const PRESENTATION_STAGE_DELAY_MS = 2500
export const PRESENTATION_REVIEW_PAUSE_MS = 850
export const PRESENTATION_SAMPLE_TRANSCRIPT = `Sample transcript for presentation only — this was not transcribed from the selected video.\n\nToday we're making a simple vegetable pulao. First, rinse one cup of rice. Warm a little oil in a pan and add chopped onion. Stir until the onion softens. Add the rinsed rice and two cups of water. Cover and cook until the rice is tender. Let it rest, then serve.`

export interface DemoVideoFile {
  name: string
  type: string
  size: number
}

export interface SavedPresentationDemo {
  id: string
  videoName: string
  transcript: string
  savedAt: string
  transcriptEdited: boolean
  provenance: 'presentation_demo_sample'
}

export interface DemoStorage {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
}

export function presentationStageSchedule(stageCount = 4, delayMs = PRESENTATION_STAGE_DELAY_MS): number[] {
  return Array.from({ length: stageCount }, (_, index) => delayMs * (index + 1))
}

export function presentationDemoDuration(stageCount = 4): number {
  const schedule = presentationStageSchedule(stageCount)
  return (schedule.at(-1) ?? 0) + PRESENTATION_REVIEW_PAUSE_MS
}

export function presentationStageState(index: number, completedStage: number, stageCount = 4): 'complete' | 'active' | 'pending' {
  if (index <= completedStage) return 'complete'
  if (completedStage < stageCount - 1 && index === completedStage + 1) return 'active'
  return 'pending'
}

export function validateDemoVideo(file: DemoVideoFile): string | null {
  const extension = file.name.split('.').pop()?.toLowerCase()
  const allowedTypes: Record<string, string[]> = {
    mp4: ['video/mp4'],
    mov: ['video/quicktime', 'video/x-quicktime', 'video/mp4'],
    webm: ['video/webm'],
  }
  if (!extension || !allowedTypes[extension]?.includes(file.type.toLowerCase())) {
    return 'Choose an MP4, MOV or WebM video with a supported video type.'
  }
  if (!Number.isFinite(file.size) || file.size <= 0) return 'This video file is empty.'
  if (file.size > 500 * 1024 * 1024) return 'Choose a video smaller than 500 MB for this local presentation.'
  return null
}

export function loadSavedPresentationDemo(storage: DemoStorage = window.localStorage): SavedPresentationDemo | null {
  try {
    const value = storage.getItem(PRESENTATION_DEMO_KEY)
    if (!value) return null
    const parsed = JSON.parse(value) as Partial<SavedPresentationDemo>
    if (typeof parsed.id !== 'string' || typeof parsed.videoName !== 'string' ||
        typeof parsed.transcript !== 'string' || typeof parsed.savedAt !== 'string' ||
        typeof parsed.transcriptEdited !== 'boolean' || parsed.provenance !== 'presentation_demo_sample') return null
    return parsed as SavedPresentationDemo
  } catch {
    return null
  }
}

export function persistPresentationDemo(
  input: Omit<SavedPresentationDemo, 'savedAt' | 'provenance'>,
  storage: DemoStorage = window.localStorage,
): SavedPresentationDemo {
  if (!input.transcript.trim()) throw new Error('Enter a transcript before saving the demo result.')
  const existing = loadSavedPresentationDemo(storage)
  if (existing && existing.id === input.id && existing.videoName === input.videoName &&
      existing.transcript === input.transcript && existing.transcriptEdited === input.transcriptEdited) return existing
  const result: SavedPresentationDemo = {
    ...input,
    savedAt: new Date().toISOString(),
    provenance: 'presentation_demo_sample',
  }
  storage.setItem(PRESENTATION_DEMO_KEY, JSON.stringify(result))
  return result
}
