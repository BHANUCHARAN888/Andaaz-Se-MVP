import { Link } from 'react-router-dom'
import { ArrowLeft, FileVideo2, RotateCcw, Sparkles } from 'lucide-react'
import { Button } from '../components/Button'
import { useVideoFlow } from '../context/VideoContext'

export function DemoSavedPage() {
  const { savedPresentationDemo } = useVideoFlow()
  if (!savedPresentationDemo) return <section className="saved-empty"><h2>No demo result has been saved</h2><Button to="/demo/start">Start the presentation demo</Button></section>
  return <section className="demo-complete-page demo-saved-page">
    <span className="eyebrow"><Sparkles size={14}/> Saved in this browser</span>
    <h1>Your saved<br/><em>demo result.</em></h1>
    <article className="demo-saved-result-card">
      <span className="sample-badge"><Sparkles size={13}/> Presentation demo · sample transcript</span>
      <div className="demo-result-file"><FileVideo2 size={18}/><strong>{savedPresentationDemo.videoName}</strong></div>
      <p className="demo-result-provenance">{savedPresentationDemo.transcriptEdited ? 'Sample text edited by presenter' : 'Sample text, not transcribed from the video'}</p>
      <blockquote>{savedPresentationDemo.transcript}</blockquote>
      <small>Saved {new Date(savedPresentationDemo.savedAt).toLocaleString()}</small>
    </article>
    <div className="demo-complete-actions"><Button variant="secondary" to="/demo/start"><RotateCcw size={16}/> Start another demo</Button><Link to="/" className="back-link"><ArrowLeft size={16}/> Return home</Link></div>
  </section>
}
