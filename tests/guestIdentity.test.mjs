import test from 'node:test'
import assert from 'node:assert/strict'
import { createGuestResolver, isGuestUuid, requireMatchingGuestUuid } from '../src/services/guestIdentity.ts'
import { createJobPayload, createUploadPayload } from '../src/services/requestPayloads.ts'

const guestId = '5a267a37-8c11-4bdf-9e15-65717ef21b41'
const otherGuestId = 'a94ea706-7587-4d70-9d0f-222858c3374b'

function memoryStorage(initial = {}) {
  const values = new Map(Object.entries(initial))
  return {
    values,
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  }
}

test('a missing ID creates one guest and shares the in-flight request', async () => {
  const storage = memoryStorage()
  let creations = 0
  const resolver = createGuestResolver({
    getGuest: async id => ({ id }),
    createGuest: async () => { creations += 1; await new Promise(resolve => setTimeout(resolve, 10)); return { id: guestId } },
  }, storage, 'guest-id')

  const [first, second] = await Promise.all([resolver(), resolver()])
  assert.equal(creations, 1)
  assert.equal(first.id, guestId)
  assert.equal(second.id, guestId)
  assert.equal(storage.getItem('guest-id'), guestId)
})

test('a valid stored guest is retrieved and reused without creating another', async () => {
  const storage = memoryStorage({ 'guest-id': guestId })
  let lookups = 0
  let creations = 0
  const resolver = createGuestResolver({
    getGuest: async id => { lookups += 1; return { id } },
    createGuest: async () => { creations += 1; return { id: otherGuestId } },
  }, storage, 'guest-id')

  assert.equal((await resolver()).id, guestId)
  assert.equal(lookups, 1)
  assert.equal(creations, 0)
  assert.equal(storage.getItem('guest-id'), guestId)
})

test('an invalid stored ID is discarded and recovered through guest creation', async () => {
  const storage = memoryStorage({ 'guest-id': '' })
  let lookups = 0
  const resolver = createGuestResolver({
    getGuest: async id => { lookups += 1; return { id } },
    createGuest: async () => ({ id: guestId }),
  }, storage, 'guest-id')

  assert.equal((await resolver()).id, guestId)
  assert.equal(lookups, 0)
  assert.equal(storage.getItem('guest-id'), guestId)
})

test('a malformed guest response is never stored or forwarded', async () => {
  const storage = memoryStorage()
  const resolver = createGuestResolver({
    getGuest: async id => ({ id }),
    createGuest: async () => ({ id: '' }),
  }, storage, 'guest-id')

  await assert.rejects(resolver(), /invalid guest ID/)
  assert.equal(storage.getItem('guest-id'), null)
})

test('upload and job payload builders send the same validated UUID', () => {
  assert.equal(isGuestUuid(guestId), true)
  const file = new File(['video'], 'family.mp4', { type: 'video/mp4' })
  const uploadBody = createUploadPayload(file, guestId)
  const jobBody = createJobPayload('upload-123', guestId)

  assert.equal(uploadBody.get('guest_id'), guestId)
  assert.equal(uploadBody.get('file').name, 'family.mp4')
  assert.deepEqual(jobBody, { upload_id: 'upload-123', guest_id: guestId })
  assert.equal(JSON.parse(JSON.stringify(jobBody)).guest_id, guestId)
  assert.throws(() => createUploadPayload(file, ''), /valid guest UUID/)
  assert.throws(() => createJobPayload('upload-123', 'not-a-uuid'), /valid guest UUID/)
  assert.throws(() => requireMatchingGuestUuid(guestId, otherGuestId), /different guest/)
})
