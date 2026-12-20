import type { Guest, Job, Pipeline } from './api.ts'

export const PROCESSING_STAGES = [
  'Preparing video',
  'Transcribing speech',
  'Inspecting cooking frames',
  'Generating and saving recipe',
] as const

export const JOB_POLL_INTERVAL_MS = 900
export const PIPELINE_POLL_INTERVAL_MS = 900
export const COMPLETION_DISPLAY_MS = 600
export const PARTIAL_COMPLETION_DISPLAY_MS = 1800

export interface ProcessingContext {
  dishName: string
  cookName: string
  language: 'English' | 'Hindi' | 'Telugu'
}

const JOB_STAGE_INDEX: Record<string, number> = {
  queued: 0,
  extracting_audio: 0,
  sampling_frames: 0,
  ready_for_transcription: 1,
  completed: -1,
  failed: -1,
}

const PIPELINE_STAGE_INDEX: Record<string, number> = {
  queued: 0,
  preparing: 0,
  transcription: 1,
  visual_analysis: 2,
  recipe_generation: 3,
  completed: PROCESSING_STAGES.length,
  failed: -1,
}

export function stageIndex(
  job?: Pick<Job, 'status'> | null,
  pipe?: Pick<Pipeline, 'status' | 'stage'> | null,
): number {
  if (pipe) {
    if (pipe.status === 'completed') return PROCESSING_STAGES.length
    if (pipe.status === 'failed') return -1
    return PIPELINE_STAGE_INDEX[pipe.stage] ?? 0
  }
  return JOB_STAGE_INDEX[job?.status ?? 'queued'] ?? 0
}

export function visualStagePresentation(pipeline?: Pick<Pipeline,
  'status' | 'stage' | 'failed_stage' | 'visual_analysis_status' | 'visual_analysis_mode' | 'visual_analysis_error'> | null) {
  if (!pipeline) return { kind: 'pending' as const, label: 'Inspecting cooking frames', detail: null }
  if (pipeline.visual_analysis_status === 'completed' && pipeline.visual_analysis_mode === 'frames_only') {
    return { kind: 'frames_only' as const, label: 'Frames sampled (no semantic analysis)', detail: 'Frames do not identify ingredients or cooking actions.' }
  }
  if (pipeline.visual_analysis_status === 'completed') {
    return { kind: 'completed' as const, label: 'Inspecting cooking frames', detail: null }
  }
  const unavailable = pipeline.visual_analysis_status === 'failed' || pipeline.failed_stage === 'visual_analysis' ||
    (pipeline.status === 'completed' && pipeline.visual_analysis_status !== 'completed')
  if (unavailable) {
    return {
      kind: 'unavailable' as const,
      label: 'Visual analysis unavailable',
      detail: pipeline.visual_analysis_error || (pipeline.status === 'completed'
        ? 'Recipe uses transcript evidence only.'
        : 'Recipe generation can continue from transcript evidence if sufficient.'),
    }
  }
  return { kind: 'pending' as const, label: 'Inspecting cooking frames', detail: null }
}

export function pauseWithAbort(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) {
    return Promise.reject(new DOMException('Cancelled', 'AbortError'))
  }
  return new Promise<void>((resolve, reject) => {
    const onAbort = () => {
      globalThis.clearTimeout(timer)
      reject(new DOMException('Cancelled', 'AbortError'))
    }
    const timer = globalThis.setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

function isNotFoundStatus(error: unknown): boolean {
  return (
    typeof error === 'object' &&
    error !== null &&
    'status' in error &&
    (error as { status?: unknown }).status === 404
  )
}

export interface ProcessingFlowDeps {
  refreshGuest: (fallbackId?: string) => Promise<Guest>
  getJob: (jobId: string, guestId: string) => Promise<Job>
  getPipeline: (jobId: string, guestId: string) => Promise<Pipeline>
  startPipeline: (
    jobId: string,
    guestId: string,
    context: ProcessingContext,
    retry?: boolean,
  ) => Promise<Pipeline>
  submitManualTranscript?: (jobId: string, guestId: string, text: string) => Promise<unknown>
  pause?: (ms: number, signal: AbortSignal) => Promise<void>
  jobPollIntervalMs?: number
  pipelinePollIntervalMs?: number
  completionDisplayMs?: number
}

export interface ProcessingFlowCallbacks {
  isCurrent: () => boolean
  onJob: (job: Job) => void
  onPipeline: (pipeline: Pipeline) => void
  onCompleted: (pipeline: Pipeline) => void
  onNavigate: (recipeId: string) => void
  onFailure: (message: string) => void
}

export async function runProcessingFlow(params: {
  jobId: string
  guestId: string
  context: ProcessingContext
  transcriptionMode?: 'automatic' | 'manual'
  manualTranscript?: string
  signal: AbortSignal
  deps: ProcessingFlowDeps
  callbacks: ProcessingFlowCallbacks
}): Promise<void> {
  const { jobId, guestId, context, signal, deps, callbacks, transcriptionMode, manualTranscript } = params
  const pause = deps.pause ?? pauseWithAbort
  const jobPollMs = deps.jobPollIntervalMs ?? JOB_POLL_INTERVAL_MS
  const pipelinePollMs = deps.pipelinePollIntervalMs ?? PIPELINE_POLL_INTERVAL_MS
  const active = () => callbacks.isCurrent() && !signal.aborted
  let navigated = false

  const identity = await deps.refreshGuest(guestId)
  if (!active()) return

  let currentJob = await deps.getJob(jobId, identity.id)
  if (!active()) return
  callbacks.onJob(currentJob)

  let unchangedJobPolls = 0
  while (active() && currentJob.status !== 'completed' && currentJob.status !== 'failed') {
    await pause(jobPollMs * Math.min(3, 1 + unchangedJobPolls), signal)
    if (!active()) return
    const nextJob = await deps.getJob(jobId, identity.id)
    if (!active()) return
    unchangedJobPolls = nextJob.status === currentJob.status ? unchangedJobPolls + 1 : 0
    currentJob = nextJob
    callbacks.onJob(currentJob)
  }
  if (!active()) return

  if (currentJob.status === 'failed') {
    callbacks.onFailure(currentJob.error_message || 'Video preprocessing failed. You can retry.')
    return
  }

  let currentPipeline: Pipeline
  try {
    currentPipeline = await deps.getPipeline(jobId, identity.id)
  } catch (error) {
    if (!isNotFoundStatus(error)) throw error
    if (!active()) return
    if (transcriptionMode === 'manual') {
      if (!manualTranscript?.trim() || manualTranscript.length > 20000) throw new Error('Enter the manual transcript in the context step before continuing.')
      if (!deps.submitManualTranscript) throw new Error('Manual transcript submission is unavailable.')
      await deps.submitManualTranscript(jobId, identity.id, manualTranscript)
      if (!active()) return
    }
    currentPipeline = await deps.startPipeline(jobId, identity.id, context)
  }
  if (!active()) return
  callbacks.onPipeline(currentPipeline)

  let unchangedPipelinePolls = 0
  while (active() && currentPipeline.status !== 'completed' && currentPipeline.status !== 'failed') {
    await pause(pipelinePollMs * Math.min(3, 1 + unchangedPipelinePolls), signal)
    if (!active()) return
    const nextPipeline = await deps.getPipeline(jobId, identity.id)
    if (!active()) return
    unchangedPipelinePolls = nextPipeline.status === currentPipeline.status && nextPipeline.stage === currentPipeline.stage
      ? unchangedPipelinePolls + 1 : 0
    currentPipeline = nextPipeline
    callbacks.onPipeline(currentPipeline)
  }
  if (!active()) return

  if (currentPipeline.status === 'failed') {
    callbacks.onFailure(
      currentPipeline.error_details ||
        `The ${currentPipeline.failed_stage || 'processing'} stage failed. You can retry.`,
    )
    return
  }

  if (!currentPipeline.recipe_id) {
    throw new Error(
      'Processing completed but the recipe is not available yet. Refresh or retry the connection.',
    )
  }

  callbacks.onCompleted(currentPipeline)
  const completionMs = deps.completionDisplayMs ?? (currentPipeline.partial_completion ? PARTIAL_COMPLETION_DISPLAY_MS : COMPLETION_DISPLAY_MS)
  await pause(completionMs, signal)
  if (!active() || navigated) return
  navigated = true
  callbacks.onNavigate(currentPipeline.recipe_id)
}

export async function executeProcessingRetry(params: {
  jobId: string
  guestId: string
  jobStatus?: string
  pipelineStatus?: string
  context: ProcessingContext
  deps: {
    refreshGuest: (fallbackId?: string) => Promise<Guest>
    retryJob: (jobId: string, guestId: string) => Promise<Job>
    startPipeline: (
      jobId: string,
      guestId: string,
      context: ProcessingContext,
      retry?: boolean,
    ) => Promise<Pipeline>
  }
  callbacks: {
    onJobRetried: (job: Job) => void
    onPipelineRetried: (pipeline: Pipeline) => void
  }
}): Promise<void> {
  const { jobId, guestId, jobStatus, pipelineStatus, context, deps, callbacks } = params
  const identity = await deps.refreshGuest(guestId)
  if (jobStatus === 'failed') {
    const retriedJob = await deps.retryJob(jobId, identity.id)
    callbacks.onJobRetried(retriedJob)
  } else if (pipelineStatus === 'failed') {
    const retriedPipeline = await deps.startPipeline(jobId, identity.id, context, true)
    callbacks.onPipelineRetried(retriedPipeline)
  }
}
