import test, { after } from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import { runProcessingFlow } from '../src/services/processingFlow.ts'
import { isValidManualTranscript, evidenceLabel, hasTimestamp, formatTimestamp, resolveTranscriptionMode } from '../src/services/transcriptPresentation.ts'

const server = await createServer({ configFile: false, envDir: false, appType: 'custom',
  server: { middlewareMode: true, hmr: false, watch: null }, optimizeDeps: { noDiscovery: true, include: [] } })
after(async () => { await server.close() })
const { TranscriptModeField } = await server.ssrLoadModule('/src/components/TranscriptModeField.tsx')
const { EvidenceTimestamp } = await server.ssrLoadModule('/src/components/EvidenceTimestamp.tsx')

test('automatic is the default and manual mode reveals the bounded text area', () => {
  assert.equal(resolveTranscriptionMode(), 'automatic')
  const props = { onModeChange() {}, onTextChange() {}, text: '' }
  const automatic = renderToStaticMarkup(React.createElement(TranscriptModeField, { ...props, mode: resolveTranscriptionMode() }))
  assert.match(automatic, /Automatic transcription/)
  assert.match(automatic, /aria-pressed="true"/)
  assert.doesNotMatch(automatic, /<textarea/)
  const manual = renderToStaticMarkup(React.createElement(TranscriptModeField, { ...props, mode: 'manual' }))
  assert.match(manual, /Manual transcript/)
  assert.match(manual, /<textarea/)
  assert.match(manual, /maxLength="20000"/i)
})

test('blank and oversized manual transcripts are invalid', () => {
  assert.equal(isValidManualTranscript('  \n '), false)
  assert.equal(isValidManualTranscript('x'.repeat(20001)), false)
  assert.equal(isValidManualTranscript('Add rice.\nStir.'), true)
})

function flow({ mode = 'manual', submit = async () => {}, existing = false, text = 'Add rice.' } = {}) {
  const events = []
  const missing = Object.assign(new Error('Not found'), { status: 404 })
  const completed = { id: 'p', job_id: 'j', status: 'completed', stage: 'completed', recipe_id: 'r' }
  const promise = runProcessingFlow({
    jobId: 'j', guestId: 'g', context: { dishName: '', cookName: '', language: 'English' },
    transcriptionMode: mode, manualTranscript: text, signal: new AbortController().signal,
    deps: {
      refreshGuest: async () => ({ id: 'g' }),
      getJob: async () => { events.push('preprocessing'); return { status: 'completed' } },
      getPipeline: async () => { events.push('get-pipeline'); if (!existing) throw missing; return completed },
      submitManualTranscript: async (...args) => { events.push('manual'); assert.deepEqual(args, ['j', 'g', text]); return submit() },
      startPipeline: async () => { events.push('start'); return completed },
      pause: async () => {},
    },
    callbacks: { isCurrent: () => true, onJob() {}, onPipeline() {}, onCompleted() {},
      onNavigate: () => events.push('navigate'), onFailure: message => events.push(message) },
  })
  return { events, promise }
}

test('manual submission follows preprocessing and precedes pipeline startup', async () => {
  const { events, promise } = flow()
  await promise
  assert.deepEqual(events, ['preprocessing', 'get-pipeline', 'manual', 'start', 'navigate'])
})

test('failed or blank manual submission never starts the pipeline', async () => {
  const failed = flow({ submit: async () => { throw new Error('Submission failed') } })
  await assert.rejects(failed.promise, /Submission failed/)
  assert.deepEqual(failed.events, ['preprocessing', 'get-pipeline', 'manual'])
  const blank = flow({ text: '  ' })
  await assert.rejects(blank.promise, /Enter the manual transcript/)
  assert.deepEqual(blank.events, ['preprocessing', 'get-pipeline'])
})

test('automatic flow and existing pipeline reuse do not submit manual text', async () => {
  const automatic = flow({ mode: 'automatic' })
  await automatic.promise
  assert.deepEqual(automatic.events, ['preprocessing', 'get-pipeline', 'start', 'navigate'])
  const existing = flow({ existing: true, text: '' })
  await existing.promise
  assert.deepEqual(existing.events, ['preprocessing', 'get-pipeline', 'navigate'])
})

test('only manual spoken evidence receives the user-provided label', () => {
  assert.equal(evidenceLabel({ evidence_type: 'spoken', transcript_source: 'user_provided' }), 'User-provided transcript')
  assert.equal(evidenceLabel({ evidence_type: 'spoken', transcript_source: null }), 'Spoken evidence')
  assert.equal(evidenceLabel({ evidence_type: 'visual', transcript_source: 'user_provided' }), 'Visual evidence')
})

test('missing timestamps have no seek control; valid timestamps seek normally', () => {
  for (const seconds of [null, undefined, NaN, -1]) {
    assert.equal(hasTimestamp(seconds), false)
    const markup = renderToStaticMarkup(React.createElement(EvidenceTimestamp, { seconds, hasVideo: true, onSeek() {} }))
    assert.match(markup, /Timestamp unavailable/)
    assert.doesNotMatch(markup, /<button|00:00/)
  }
  assert.equal(formatTimestamp(65), '01:05')
  let sought
  const element = EvidenceTimestamp({ seconds: 65, hasVideo: true, onSeek: value => { sought = value } })
  assert.equal(element.type, 'button')
  element.props.onClick()
  assert.equal(sought, 65)
  const markup = renderToStaticMarkup(React.createElement(EvidenceTimestamp, { seconds: 0, hasVideo: true, onSeek() {} }))
  assert.match(markup, /00:00/)
})
