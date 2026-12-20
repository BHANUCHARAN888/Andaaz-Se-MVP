import { Play } from 'lucide-react'
import { formatTimestamp, hasTimestamp } from '../services/transcriptPresentation'

export function EvidenceTimestamp({ seconds, hasVideo, onSeek, showIcon = false }: {
  seconds?: number | null
  hasVideo: boolean
  onSeek: (seconds: number) => void
  showIcon?: boolean
}) {
  if (!hasTimestamp(seconds)) return <span className="section-helper">Timestamp unavailable</span>
  return <button type="button" className="timestamp" onClick={() => onSeek(seconds)} disabled={!hasVideo}>
    {showIcon && <Play size={12} fill="currentColor"/>}{formatTimestamp(seconds)}
  </button>
}
