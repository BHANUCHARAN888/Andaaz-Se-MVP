import { Link } from 'react-router-dom'
import { ArrowRight, Check, FileVideo2, RotateCcw, Sparkles } from 'lucide-react'
import { Button } from '../components/Button'
import { useVideoFlow } from '../context/VideoContext'

export function DemoCompletePage() {
  const { savedPresentationDemo } = useVideoFlow()
  if (!savedPresentationDemo) return <section className="saved-empty"><h2>No saved demo transcript yet</h2><Button to="/demo/start">Start the presentation demo</Button></section>
  return <section className="demo-complete-page">
    <div className="demo-success-mark"><Check size={28}/></div>
    <span className="eyebrow"><Sparkles size={14}/> Presentation demo saved</span>
    <h1>Ready to share<br/><em>the story.</em></h1>
    <p className="demo-complete-lede">Your editable presentation transcript is saved in this browser. The simulated stages did not create a backend job or claim actual AI processing.</p>
    <article className="demo-saved-result-card">
      <span className="sample-badge"><Sparkles size={13}/> Presentation demo · sample transcript</span>
      <div className="demo-result-file"><FileVideo2 size={18}/><strong>{savedPresentationDemo.videoName}</strong></div>
      <p className="demo-result-provenance">{savedPresentationDemo.transcriptEdited ? 'Sample text edited by presenter' : 'Sample text, not transcribed from the video'}</p>
      <blockquote>{savedPresentationDemo.transcript}</blockquote>
      <small>Saved {new Date(savedPresentationDemo.savedAt).toLocaleString()}</small>
    </article>
    <div className="demo-complete-actions"><Button variant="secondary" to="/demo/saved">View saved result <ArrowRight size={16}/></Button><Button to="/demo/start"><RotateCcw size={16}/> Start another demo</Button></div>
    <Link className="demo-return-link" to="/">Return to Andaaz Se</Link>
  </section>
}
