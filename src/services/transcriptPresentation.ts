export const MAX_MANUAL_TRANSCRIPT_LENGTH = 20000

export function isValidManualTranscript(text: string): boolean {
  return text.trim().length > 0 && text.length <= MAX_MANUAL_TRANSCRIPT_LENGTH
}

export function hasTimestamp(value?: number | null): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
}

export function formatTimestamp(seconds: number): string {
  return String(Math.floor(seconds / 60)).padStart(2, '0') + ':' + String(Math.floor(seconds % 60)).padStart(2, '0')
}

export function evidenceLabel(evidence: { evidence_type: string; transcript_source?: string | null }): string {
  if (evidence.evidence_type === 'visual') return 'Visual evidence'
  if (evidence.evidence_type === 'spoken' && evidence.transcript_source === 'user_provided') return 'User-provided transcript'
  return 'Spoken evidence'
}

export function resolveTranscriptionMode(mode?: 'automatic' | 'manual'): 'automatic' | 'manual' {
  return mode ?? 'automatic'
}
