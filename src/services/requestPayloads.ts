import { requireGuestUuid } from './guestIdentity.ts'

export function createUploadPayload(file: File, guestId: string): FormData {
  requireGuestUuid(guestId)
  const body = new FormData()
  body.append('file', file)
  body.append('guest_id', guestId)
  return body
}

export function createJobPayload(uploadId: string, guestId: string): { upload_id: string; guest_id: string } {
  requireGuestUuid(guestId)
  if (!uploadId.trim()) throw new Error('An upload ID is required before creating a job.')
  return { upload_id: uploadId, guest_id: guestId }
}
