import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ArrowLeft, ArrowRight, FileText, Save, Sparkles } from 'lucide-react'
import { Button } from '../components/Button'
import { useVideoFlow } from '../context/VideoContext'

export function DemoTranscriptPage() {
  const { presentationDemo, setPresentationDemoTranscript, savePresentationDemo } = useVideoFlow()
  const navigate = useNavigate()
  const [error, setError] = useState(''), [saving, setSaving] = useState(false)
  if (!presentationDemo) return <section className="saved-empty"><h2>Start the demo first</h2><Button to="/demo/start">Choose a video</Button></section>
  const save = () => {
    if (saving || !presentationDemo.transcriptText.trim()) return
    setSaving(true)
    try {
      savePresentationDemo()
      navigate('/demo/complete')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'The demo transcript could not be saved in this browser.')
      setSaving(false)
    }
  }
  return <section className="flow-page demo-transcript-page">
    <div className="flow-top"><span className="eyebrow"><FileText size={14}/> Transcript review · demo sample</span><div className="progress"><span className="complete"/></div></div>
    <div className="flow-heading"><span className="flow-kicker"><Sparkles size={16}/> Your words, ready to shape</span><h1>Review the<br/><em>transcript.</em></h1><p>Edit the sample text for your presentation, then save it with the video filename.</p></div>
    <div className="demo-transcript-card">
      <div className="demo-transcript-provenance"><span><Sparkles size={15}/></span><div><strong>Presentation sample — not transcribed from the video</strong><small>This sample was not produced by speech recognition. Your edits are saved only in this browser.</small></div></div>
      <label className="demo-transcript-label" htmlFor="demo-transcript">Sample cooking transcript</label>
      <textarea id="demo-transcript" value={presentationDemo.transcriptText} onChange={event => { setError(''); setPresentationDemoTranscript(event.target.value) }} rows={10} maxLength={20000} spellCheck aria-describedby="demo-transcript-count" />
      <div className="demo-transcript-footer"><small id="demo-transcript-count">{presentationDemo.transcriptText.length.toLocaleString()} / 20,000 characters</small><small>Editable presentation content</small></div>
    </div>
    {error && <p className="form-error" role="alert">{error}</p>}
    <div className="flow-footer"><Link to="/demo/start" className="back-link"><ArrowLeft size={16}/> Start over</Link><Button onClick={save} disabled={saving||!presentationDemo.transcriptText.trim()}><Save size={16}/> {saving?'Saving…':'Save transcript'} <ArrowRight size={16}/></Button></div>
  </section>
}
