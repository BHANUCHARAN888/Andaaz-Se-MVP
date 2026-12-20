import test from 'node:test'
import assert from 'node:assert/strict'
import {
  COMPLETION_DISPLAY_MS,
  JOB_POLL_INTERVAL_MS,
  PIPELINE_POLL_INTERVAL_MS,
  PARTIAL_COMPLETION_DISPLAY_MS,
  PROCESSING_STAGES,
  executeProcessingRetry,
  pauseWithAbort,
  runProcessingFlow,
  stageIndex,
  visualStagePresentation,
} from '../src/services/processingFlow.ts'

test('exposes four backend-aligned processing stages and reachable stage indices', () => {
  assert.deepEqual(PROCESSING_STAGES, [
    'Preparing video',
    'Transcribing speech',
    'Inspecting cooking frames',
    'Generating and saving recipe',
  ])

  const mapped = [
    stageIndex(undefined, { status: 'queued', stage: 'queued' }),
    stageIndex(undefined, { status: 'processing', stage: 'preparing' }),
    stageIndex(undefined, { status: 'processing', stage: 'transcription' }),
    stageIndex(undefined, { status: 'processing', stage: 'visual_analysis' }),
    stageIndex(undefined, { status: 'processing', stage: 'recipe_generation' }),
  ]
  assert.deepEqual(mapped, [0, 0, 1, 2, 3])
  assert.deepEqual(new Set(mapped), new Set([0, 1, 2, 3]))
})

test('maps completed to all stages done and failed to -1', () => {
  assert.equal(
    stageIndex(
      { status: 'completed' },
      { status: 'completed', stage: 'completed' },
    ),
    PROCESSING_STAGES.length,
  )
  assert.equal(
    stageIndex(
      { status: 'completed' },
      { status: 'failed', stage: 'failed' },
    ),
    -1,
  )
  assert.equal(
    stageIndex(
      { status: 'completed' },
      { status: 'failed', stage: 'visual_analysis' },
    ),
    -1,
  )
  assert.equal(stageIndex({ status: 'failed' }, undefined), -1)
})

test('uses faster sub-second pipeline polling and ~600ms completion display delay', () => {
  assert.ok(JOB_POLL_INTERVAL_MS >= 800 && JOB_POLL_INTERVAL_MS <= 1000)
  assert.ok(PIPELINE_POLL_INTERVAL_MS >= 800 && PIPELINE_POLL_INTERVAL_MS <= 1000)
  assert.equal(COMPLETION_DISPLAY_MS, 600)
})

test('reports unavailable visual analysis beside transcript-only recipe completion', () => {
  assert.deepEqual(visualStagePresentation({
    status: 'completed', stage: 'completed', visual_analysis_status: 'failed',
  }), {
    kind: 'unavailable', label: 'Visual analysis unavailable',
    detail: 'Recipe uses transcript evidence only.',
  })
  assert.deepEqual(visualStagePresentation({
    status: 'completed', stage: 'completed', visual_analysis_status: 'completed', visual_analysis_mode: 'frames_only',
  }), {
    kind: 'frames_only', label: 'Frames sampled (no semantic analysis)',
    detail: 'Frames do not identify ingredients or cooking actions.',
  })
  assert.equal(PARTIAL_COMPLETION_DISPLAY_MS, 1800)
})

test('renders completed state and waits before navigating once to the recipe', async () => {
  const events = []
  const controller = new AbortController()
  const jobPollResponses = [
    { id: 'job-1', upload_id: 'up-1', status: 'extracting_audio' },
    { id: 'job-1', upload_id: 'up-1', status: 'completed' },
  ]
  const pipelinePollResponses = [
    { id: 'pipe-1', job_id: 'job-1', status: 'processing', stage: 'transcription' },
    { id: 'pipe-1', job_id: 'job-1', status: 'processing', stage: 'visual_analysis' },
    { id: 'pipe-1', job_id: 'job-1', status: 'processing', stage: 'recipe_generation' },
    { id: 'pipe-1', job_id: 'job-1', status: 'completed', stage: 'completed', recipe_id: 'recipe-42' },
  ]
  let jobIdx = 0
  let pipeIdx = 0

  await runProcessingFlow({
    jobId: 'job-1',
    guestId: 'guest-1',
    context: { dishName: 'Pasta', cookName: 'Amma', language: 'English' },
    signal: controller.signal,
    deps: {
      refreshGuest: async id => ({ id }),
      getJob: async () => jobPollResponses[Math.min(jobIdx++, jobPollResponses.length - 1)],
      getPipeline: async () => {
        if (pipeIdx === 0) {
          pipeIdx += 1
          const err = new Error('Not found')
          err.status = 404
          throw err
        }
        return pipelinePollResponses[Math.min(pipeIdx++ - 1, pipelinePollResponses.length - 1)]
      },
      startPipeline: async () => ({ id: 'pipe-1', job_id: 'job-1', status: 'queued', stage: 'queued' }),
      pause: async ms => {
        events.push(`pause:${ms}`)
      },
    },
    callbacks: {
      isCurrent: () => true,
      onJob: j => events.push(`job:${j.status}`),
      onPipeline: p => events.push(`pipeline:${p.status}:${p.stage}`),
      onCompleted: p => events.push(`completed:${p.stage}:${p.recipe_id}`),
      onNavigate: recipeId => events.push(`navigate:${recipeId}`),
      onFailure: msg => events.push(`failure:${msg}`),
    },
  })

  assert.deepEqual(events, [
    'job:extracting_audio',
    `pause:${JOB_POLL_INTERVAL_MS}`,
    'job:completed',
    'pipeline:queued:queued',
    `pause:${PIPELINE_POLL_INTERVAL_MS}`,
    'pipeline:processing:transcription',
    `pause:${PIPELINE_POLL_INTERVAL_MS}`,
    'pipeline:processing:visual_analysis',
    `pause:${PIPELINE_POLL_INTERVAL_MS}`,
    'pipeline:processing:recipe_generation',
    `pause:${PIPELINE_POLL_INTERVAL_MS}`,
    'pipeline:completed:completed',
    'completed:completed:recipe-42',
    `pause:${COMPLETION_DISPLAY_MS}`,
    'navigate:recipe-42',
  ])
})

test('aborting during completion display delay prevents navigation', async () => {
  const events = []
  const controller = new AbortController()

  await assert.rejects(
    runProcessingFlow({
      jobId: 'job-2',
      guestId: 'guest-1',
      context: { dishName: '', cookName: '', language: 'English' },
      signal: controller.signal,
      deps: {
        refreshGuest: async id => ({ id }),
        getJob: async () => ({ id: 'job-2', upload_id: 'up-2', status: 'completed' }),
        getPipeline: async () => ({
          id: 'pipe-2',
          job_id: 'job-2',
          status: 'completed',
          stage: 'completed',
          recipe_id: 'recipe-99',
        }),
        startPipeline: async () => {
          throw new Error('should not start existing pipeline')
        },
        pause: async (ms, signal) => {
          events.push(`pause-start:${ms}`)
          controller.abort()
          return pauseWithAbort(ms, signal)
        },
      },
      callbacks: {
        isCurrent: () => true,
        onJob: j => events.push(`job:${j.status}`),
        onPipeline: p => events.push(`pipeline:${p.status}`),
        onCompleted: () => events.push('completed'),
        onNavigate: () => events.push('navigate'),
        onFailure: () => events.push('failure'),
      },
    }),
    err => err?.name === 'AbortError',
  )

  assert.deepEqual(events, [
    'job:completed',
    'pipeline:completed',
    'completed',
    `pause-start:${COMPLETION_DISPLAY_MS}`,
  ])
})

test('ignores stale responses when flow is no longer current', async () => {
  const events = []
  let current = true
  const controller = new AbortController()

  await runProcessingFlow({
    jobId: 'job-3',
    guestId: 'guest-1',
    context: { dishName: '', cookName: '', language: 'English' },
    signal: controller.signal,
    deps: {
      refreshGuest: async id => ({ id }),
      getJob: async () => {
        current = false
        return { id: 'job-3', upload_id: 'up-3', status: 'completed' }
      },
      getPipeline: async () => {
        throw new Error('should not continue')
      },
      startPipeline: async () => {
        throw new Error('should not continue')
      },
    },
    callbacks: {
      isCurrent: () => current,
      onJob: () => events.push('job'),
      onPipeline: () => events.push('pipeline'),
      onCompleted: () => events.push('completed'),
      onNavigate: () => events.push('navigate'),
      onFailure: () => events.push('failure'),
    },
  })

  assert.deepEqual(events, [])
})

test('handles failed pipeline and retries failed preprocessing or pipeline stages', async () => {
  const failures = []
  const controller = new AbortController()

  await runProcessingFlow({
    jobId: 'job-4',
    guestId: 'guest-1',
    context: { dishName: 'Pasta', cookName: '', language: 'Telugu' },
    signal: controller.signal,
    deps: {
      refreshGuest: async id => ({ id }),
      getJob: async () => ({ id: 'job-4', upload_id: 'up-4', status: 'completed' }),
      getPipeline: async () => ({
        id: 'pipe-4',
        job_id: 'job-4',
        status: 'failed',
        stage: 'failed',
        failed_stage: 'visual_analysis',
        error_details: 'Vision provider offline',
      }),
      startPipeline: async () => {
        throw new Error('should not auto-start failed pipeline')
      },
    },
    callbacks: {
      isCurrent: () => true,
      onJob: () => {},
      onPipeline: () => {},
      onCompleted: () => {
        throw new Error('must not complete on failure')
      },
      onNavigate: () => {
        throw new Error('must not navigate on failure')
      },
      onFailure: message => failures.push(message),
    },
  })
  assert.deepEqual(failures, ['Vision provider offline'])

  const retried = []
  await executeProcessingRetry({
    jobId: 'job-4',
    guestId: 'guest-1',
    jobStatus: 'failed',
    pipelineStatus: undefined,
    context: { dishName: 'Pasta', cookName: '', language: 'Telugu' },
    deps: {
      refreshGuest: async id => ({ id }),
      retryJob: async (jobId, guestId) => ({ id: jobId, upload_id: guestId, status: 'queued' }),
      startPipeline: async () => {
        throw new Error('unexpected pipeline retry')
      },
    },
    callbacks: {
      onJobRetried: job => retried.push(`job:${job.status}`),
      onPipelineRetried: () => retried.push('pipeline'),
    },
  })

  await executeProcessingRetry({
    jobId: 'job-4',
    guestId: 'guest-1',
    jobStatus: 'completed',
    pipelineStatus: 'failed',
    context: { dishName: 'Pasta', cookName: '', language: 'Telugu' },
    deps: {
      refreshGuest: async id => ({ id }),
      retryJob: async () => {
        throw new Error('unexpected job retry')
      },
      startPipeline: async (jobId, _guestId, ctx, isRetry) => ({
        id: 'pipe-4',
        job_id: jobId,
        status: 'queued',
        stage: 'queued',
        failed_stage: null,
        error_details: `${ctx.dishName}:${isRetry}`,
      }),
    },
    callbacks: {
      onJobRetried: () => retried.push('job'),
      onPipelineRetried: pipe => retried.push(`pipeline:${pipe.status}:${pipe.error_details}`),
    },
  })

  assert.deepEqual(retried, ['job:queued', 'pipeline:queued:Pasta:true'])
})


test('unchanged status polls back off and stage changes restore responsiveness', async () => {
  const jobStates = ['queued', 'queued', 'queued', 'extracting_audio', 'completed']
  const pipelineStates = [
    ['processing', 'transcription'], ['processing', 'transcription'],
    ['processing', 'transcription'], ['processing', 'visual_analysis'],
    ['completed', 'completed'],
  ]
  const delays = []
  let jobIndex = 0, pipeIndex = 0
  await runProcessingFlow({
    jobId: 'job', guestId: 'guest',
    context: { dishName: '', cookName: '', language: 'English' },
    signal: new AbortController().signal,
    deps: {
      refreshGuest: async () => ({ id: 'guest' }),
      getJob: async () => ({ id: 'job', upload_id: 'upload', status: jobStates[jobIndex++] }),
      getPipeline: async () => {
        const [status, stage] = pipelineStates[pipeIndex++]
        return { id: 'pipe', job_id: 'job', status, stage, recipe_id: status === 'completed' ? 'recipe' : null }
      },
      startPipeline: async () => { throw new Error('Unexpected start') },
      pause: async ms => { delays.push(ms) },
    },
    callbacks: {
      isCurrent: () => true, onJob: () => {}, onPipeline: () => {},
      onCompleted: () => {}, onNavigate: () => {}, onFailure: () => {},
    },
  })
  assert.deepEqual(delays, [
    JOB_POLL_INTERVAL_MS, JOB_POLL_INTERVAL_MS * 2, JOB_POLL_INTERVAL_MS * 3, JOB_POLL_INTERVAL_MS,
    PIPELINE_POLL_INTERVAL_MS, PIPELINE_POLL_INTERVAL_MS * 2, PIPELINE_POLL_INTERVAL_MS * 3,
    PIPELINE_POLL_INTERVAL_MS, COMPLETION_DISPLAY_MS,
  ])
})
