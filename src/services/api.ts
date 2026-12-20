import type { OutputLanguage } from '../types'
import { isGuestUuid, requireGuestUuid, requireMatchingGuestUuid } from './guestIdentity'
import { createJobPayload, createUploadPayload } from './requestPayloads'

const BASE = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '')
export interface Guest { id: string; display_name?: string | null }
export interface AiProviders { transcription: string; visual_analysis: string; recipe_generation: string }
export interface Capabilities {
  max_upload_bytes: number
  supported_video_types: { extension: string; mime_types: string[] }[]
  local_demo_mode?: boolean
  ai_providers?: AiProviders
}
export interface UploadRecord { id: string; guest_id: string; filename: string; content_type: string; size_bytes: number; created_at: string; duration_seconds?: number | null }
export interface Job { id: string; upload_id: string; status: string; error_message?: string | null; result?: { duration_seconds?: number; frames?: { timestamp_seconds: number }[] } | null }
export interface Pipeline { id: string; job_id: string; status: string; stage: string; failed_stage?: string | null; error_details?: string | null; visual_analysis_status?: string | null; visual_analysis_error?: string | null; visual_analysis_mode?: string | null; partial_completion?: boolean; recipe_id?: string | null }
export interface Evidence { id: string; evidence_type: string; content: string; timestamp_seconds?: number | null; source_reference?: string | null; confidence?: number | null; transcript_source?: 'user_provided' | null }
export interface Ingredient { name: string; quantity_text: string; quantity_known: boolean }
export interface RecipeStepApi { id: string; position: number; instruction: string; timestamp_seconds?: number | null; spoken_phrase?: string | null; visual_cue?: string | null; confidence?: number | null; uncertainty?: string | null; evidence: Evidence[] }
export interface RecipeApi { id: string; job_id?: string | null; guest_id: string; title: string; cook_name?: string | null; description?: string | null; language: string; ingredients: Ingredient[]; created_at: string; updated_at: string; steps: RecipeStepApi[] }
export interface Transcript { source?: 'user_provided' | 'automatic' | 'demo'; segments: { text: string; start_seconds: number | null; end_seconds: number | null; confidence?: number | null; language_code?: string | null }[] | null }
export interface RecipePatch { title?: string; steps?: { id: string; instruction: string }[] }
export class ApiError extends Error { status?: number; constructor(message: string, status?: number) { super(message); this.name = 'ApiError'; this.status = status } }
function parseGuest(value: unknown): Guest {
  if (!value || typeof value !== 'object' || !('id' in value) || !isGuestUuid(value.id)) throw new ApiError('Andaaz Se returned a missing or invalid guest UUID.')
  return value as Guest
}
async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const controller = new AbortController(), timer = window.setTimeout(() => controller.abort(), 30000)
  try {
    const response = await fetch(`${BASE}${path}`, { ...init, signal: init.signal ?? controller.signal, headers: { ...(init.body && !(init.body instanceof FormData) ? { 'Content-Type': 'application/json' } : {}), ...init.headers } })
    if (!response.ok) { let message = `Request failed (${response.status})`; try { const body = await response.json(); message = body.detail || message } catch { /* non-JSON response */ }; throw new ApiError(message, response.status) }
    if (response.status === 204) return undefined as T
    return await response.json() as T
  } catch (error) { if (error instanceof ApiError) throw error; throw new ApiError(error instanceof DOMException && error.name === 'AbortError' ? 'The server took too long to respond. Please try again.' : `Could not reach Andaaz Se at ${BASE}. Check the backend connection and try again.`) }
  finally { window.clearTimeout(timer) }
}
export const api = {
  health: async () => { const result = await request<{ status: string }>('/health'); if (result.status !== 'ok') throw new ApiError('The Andaaz Se backend is not ready. Please try again.'); return result },
  getGuest: async (id: string) => { requireGuestUuid(id); const guest = parseGuest(await request<unknown>(`/guests/${encodeURIComponent(id)}`)); if (guest.id.toLowerCase() !== id.toLowerCase()) throw new ApiError('Andaaz Se returned a different guest UUID than requested.'); return guest },
  createGuest: async () => parseGuest(await request<unknown>('/guests', { method: 'POST', body: JSON.stringify({}) })),
  capabilities: () => request<Capabilities>('/capabilities'),
  upload: (file: File, guestId: string, onProgress: (percent: number) => void) => new Promise<UploadRecord>((resolve, reject) => {
    const body = createUploadPayload(file, guestId)
    const xhr = new XMLHttpRequest(); xhr.open('POST', `${BASE}/uploads`); xhr.timeout = 10 * 60 * 1000
    xhr.upload.onprogress = event => { if (event.lengthComputable) onProgress(Math.round(event.loaded / event.total * 100)) }
    xhr.onerror = () => reject(new ApiError('Upload failed because the backend could not be reached.'))
    xhr.ontimeout = () => reject(new ApiError('Upload timed out. Try a smaller video or check your connection.'))
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          const upload = JSON.parse(xhr.responseText) as UploadRecord
          requireMatchingGuestUuid(guestId, upload.guest_id)
          resolve(upload)
        } catch (error) { reject(error instanceof Error ? error : new ApiError('The upload response did not include a valid guest UUID.')) }
      } else { let message = `Upload failed (${xhr.status})`; try { message = JSON.parse(xhr.responseText).detail || message } catch { /* ignore */ }; reject(new ApiError(message, xhr.status)) }
    }
    xhr.send(body)
  }),
  createJob: (uploadId: string, guestId: string) => request<Job>('/jobs', { method: 'POST', body: JSON.stringify(createJobPayload(uploadId, guestId)) }),
  getJob: (id: string, guestId: string) => { requireGuestUuid(guestId); return request<Job>(`/jobs/${encodeURIComponent(id)}?guest_id=${encodeURIComponent(guestId)}`) },
  retryJob: (id: string, guestId: string) => { requireGuestUuid(guestId); return request<Job>(`/jobs/${encodeURIComponent(id)}/retry`, { method: 'POST', body: JSON.stringify({ guest_id: guestId }) }) },
  startPipeline: (id: string, guestId: string, context: { dishName: string; cookName: string; language: OutputLanguage }, retry = false) => { requireGuestUuid(guestId); return request<Pipeline>(`/jobs/${encodeURIComponent(id)}/pipeline`, { method: 'POST', body: JSON.stringify({ guest_id: guestId, retry, dish_name: context.dishName || null, cook_name: context.cookName || null, language: context.language }) }) },
  getPipeline: (id: string, guestId: string) => { requireGuestUuid(guestId); return request<Pipeline>(`/jobs/${encodeURIComponent(id)}/pipeline?guest_id=${encodeURIComponent(guestId)}`) },
  getRecipe: (id: string, guestId: string) => { requireGuestUuid(guestId); return request<RecipeApi>(`/recipes/${encodeURIComponent(id)}?guest_id=${encodeURIComponent(guestId)}`) },
  listRecipes: (guestId: string) => { requireGuestUuid(guestId); return request<RecipeApi[]>(`/recipes?guest_id=${encodeURIComponent(guestId)}&limit=100`) },
  patchRecipe: (id: string, guestId: string, changes: RecipePatch) => { requireGuestUuid(guestId); return request<RecipeApi>(`/recipes/${encodeURIComponent(id)}?guest_id=${encodeURIComponent(guestId)}`, { method: 'PATCH', body: JSON.stringify(changes) }) },
  deleteRecipe: (id: string, guestId: string) => { requireGuestUuid(guestId); return request<void>(`/recipes/${encodeURIComponent(id)}?guest_id=${encodeURIComponent(guestId)}`, { method: 'DELETE' }) },
  submitManualTranscript: (jobId: string, guestId: string, text: string) => { requireGuestUuid(guestId); return request<Transcript>(`/jobs/${encodeURIComponent(jobId)}/transcription/manual?guest_id=${encodeURIComponent(guestId)}`, { method: 'POST', body: JSON.stringify({ text }) }) },
  getTranscript: (jobId: string, guestId: string) => { requireGuestUuid(guestId); return request<Transcript>(`/jobs/${encodeURIComponent(jobId)}/transcription?guest_id=${encodeURIComponent(guestId)}`) },
}
