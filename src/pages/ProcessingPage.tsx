import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { AlertCircle, Check, LoaderCircle, Sparkles } from 'lucide-react'
import { useVideoFlow } from '../context/VideoContext'
import { processingStages, runDemoProcessing } from '../services/processing'
import { Button } from '../components/Button'

export function ProcessingPage() {
  const { id = 'recipe' } = useParams(), navigate = useNavigate(), { video, recipeContext } = useVideoFlow()
  const [stage, setStage] = useState(-1), [error, setError] = useState(''), [attempt, setAttempt] = useState(0)
  useEffect(() => { if (!video) navigate('/upload', { replace: true }) }, [video, navigate])
  useEffect(() => {
    if (!video) return
    const controller = new AbortController()
    setError(''); setStage(-1)
    runDemoProcessing({ video: video.file, ...recipeContext }, setStage, controller.signal).then(() => navigate(`/recipes/${id}`, { replace: true })).catch(reason => { if (!controller.signal.aborted) { setError(reason instanceof Error ? reason.message : 'The demo run could not be completed.'); setStage(-1) } })
    return () => controller.abort()
  }, [video, recipeContext, id, navigate, attempt])
  return <section className="processing-page"><span className="eyebrow"><Sparkles size={15}/> A little kitchen magic</span><div className="processing-orbit"><span><Sparkles size={27}/></span></div><h1>Putting the pieces<br/><em>together.</em></h1><p className="processing-lede">We’re walking through the recipe steps in a local demo. This is simulated progress, not AI analysis of your video.</p><ol className="stage-list">{processingStages.map((name,index)=><li key={name} className={index < stage ? 'stage-done' : index === stage && !error ? 'stage-active' : ''}><span className="stage-icon">{index < stage ? <Check size={15}/> : index === stage && !error ? <LoaderCircle size={15}/> : <span>{String(index + 1).padStart(2,'0')}</span>}</span><span>{name}</span>{index===stage && !error && <small>In progress</small>}</li>)}</ol>{error && <div className="processing-error" role="alert"><AlertCircle size={18}/><div><strong>We couldn’t finish this demo run.</strong><p>{error}</p><Button onClick={()=>setAttempt(value=>value+1)}>Try again</Button></div></div>}<p className="demo-label">Demo processing · no video leaves this browser</p></section>
}
