import type { TranscriptionMode } from '../context/VideoContext'
import { MAX_MANUAL_TRANSCRIPT_LENGTH } from '../services/transcriptPresentation'

export function TranscriptModeField({ mode, onModeChange, text, onTextChange }: {
  mode: TranscriptionMode
  onModeChange: (mode: TranscriptionMode) => void
  text: string
  onTextChange: (text: string) => void
}) {
  return <>
    <fieldset className="language-field">
      <legend>Transcription</legend>
      <div className="language-options">
        <button type="button" className={mode === 'automatic' ? 'language-option active' : 'language-option'} aria-pressed={mode === 'automatic'} onClick={() => onModeChange('automatic')}>Automatic transcription</button>
        <button type="button" className={mode === 'manual' ? 'language-option active' : 'language-option'} aria-pressed={mode === 'manual'} onClick={() => onModeChange('manual')}>Enter transcript manually</button>
      </div>
    </fieldset>
    {mode === 'manual' && <label className="field">
      <span>Manual transcript</span>
      <textarea value={text} onChange={event => onTextChange(event.target.value)} rows={6}
        maxLength={MAX_MANUAL_TRANSCRIPT_LENGTH} required
        placeholder="Enter what the cook says, with one instruction per line if helpful." />
      <small>Enter the cook’s words from the video. Timestamps are optional and aren’t needed here. {text.length.toLocaleString()} / 20,000 characters</small>
    </label>}
  </>
}
