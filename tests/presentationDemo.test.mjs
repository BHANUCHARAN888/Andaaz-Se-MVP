import test from 'node:test'
import assert from 'node:assert/strict'
import {
  PRESENTATION_DEMO_KEY,
  PRESENTATION_REVIEW_PAUSE_MS,
  PRESENTATION_SAMPLE_TRANSCRIPT,
  presentationDemoDuration,
  loadSavedPresentationDemo,
  presentationStageSchedule,
  presentationStageState,
  persistPresentationDemo,
  validateDemoVideo,
} from '../src/services/presentationDemo.ts'

function memoryStorage() {
  const values = new Map()
  return {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
  }
}

test('accepts a selected local cooking video and rejects unsupported formats', () => {
  assert.equal(validateDemoVideo({ name: 'family-cooking.mp4', type: 'video/mp4', size: 1200 }), null)
  assert.match(validateDemoVideo({ name: 'notes.txt', type: 'text/plain', size: 1200 }), /Choose an MP4/)
  assert.match(validateDemoVideo({ name: 'empty.mov', type: 'video/quicktime', size: 0 }), /empty/)
  assert.match(validateDemoVideo({ name: 'large.webm', type: 'video/webm', size: 500 * 1024 * 1024 + 1 }), /500 MB/)
})

test('four simulated stages advance in order before review navigation', () => {
  const schedule = presentationStageSchedule(4)
  assert.deepEqual(schedule, [2500, 5000, 7500, 10000])
  assert.equal(schedule[1] - schedule[0], 2500, 'transcription stage lasts about 2.5 seconds')
  assert.equal(PRESENTATION_REVIEW_PAUSE_MS, 850)
  assert.equal(presentationDemoDuration(4), 10850)
  assert.deepEqual([0, 1, 2, 3].map(index => presentationStageState(index, -1, 4)),
    ['active', 'pending', 'pending', 'pending'])
  assert.deepEqual([0, 1, 2, 3].map(index => presentationStageState(index, 2, 4)),
    ['complete', 'complete', 'complete', 'active'])
  assert.deepEqual([0, 1, 2, 3].map(index => presentationStageState(index, 3, 4)),
    ['complete', 'complete', 'complete', 'complete'])
})

test('saves editable transcript under explicit demo provenance and reloads it', () => {
  const storage = memoryStorage()
  const result = persistPresentationDemo({
    id: 'demo-1', videoName: 'family-cooking.mp4',
    transcript: `${PRESENTATION_SAMPLE_TRANSCRIPT}\n\nEdited presenter note.`, transcriptEdited: true,
  }, storage)
  assert.equal(result.videoName, 'family-cooking.mp4')
  assert.equal(result.transcriptEdited, true)
  assert.equal(result.provenance, 'presentation_demo_sample')
  assert.deepEqual(loadSavedPresentationDemo(storage), result)
  assert.equal(loadSavedPresentationDemo(storage)?.videoName, 'family-cooking.mp4')
  assert.ok(storage.getItem(PRESENTATION_DEMO_KEY))
})

test('repeated save of the same demo does not create a second entry or change its saved timestamp', () => {
  const storage = memoryStorage()
  const input = { id: 'same-demo', videoName: 'family.mp4', transcript: 'Edited transcript', transcriptEdited: true }
  const first = persistPresentationDemo(input, storage)
  const repeated = persistPresentationDemo(input, storage)
  assert.equal(repeated.savedAt, first.savedAt)
  assert.equal(loadSavedPresentationDemo(storage)?.transcript, 'Edited transcript')
  assert.equal(loadSavedPresentationDemo(storage)?.videoName, 'family.mp4')
})

test('a second demo save replaces prior saved content rather than retaining stale transcript data', () => {
  const storage = memoryStorage()
  persistPresentationDemo({ id: 'first', videoName: 'one.mp4', transcript: 'First sample', transcriptEdited: false }, storage)
  const second = persistPresentationDemo({ id: 'second', videoName: 'two.webm', transcript: 'Second edited sample', transcriptEdited: true }, storage)
  assert.deepEqual(loadSavedPresentationDemo(storage), second)
  assert.equal(loadSavedPresentationDemo(storage)?.videoName, 'two.webm')
})

test('blank demo transcript cannot be saved', () => {
  assert.throws(() => persistPresentationDemo({ id: 'demo', videoName: 'dish.mp4', transcript: '  ', transcriptEdited: true }, memoryStorage()), /Enter a transcript/)
})
