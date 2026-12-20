import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Check, Film, LoaderCircle, Sparkles } from 'lucide-react'
import { useVideoFlow } from '../context/VideoContext'
import { PROCESSING_STAGES } from '../services/processingFlow'
import { PRESENTATION_REVIEW_PAUSE_MS, presentationStageSchedule, presentationStageState } from '../services/presentationDemo'

export function DemoProcessingPage() {
  const { presentationDemo } = useVideoFlow()
  const navigate = useNavigate()
  const [completedStage, setCompletedStage] = useState(-1)
  useEffect(() => {
    if (!presentationDemo) { navigate('/demo/start', { replace: true }); return }
    const schedule = presentationStageSchedule(PROCESSING_STAGES.length)
    const timers = schedule.map((delay, index) => window.setTimeout(() => setCompletedStage(index), delay))
    timers.push(window.setTimeout(() => navigate('/demo/transcript', { replace: true }),
      (schedule.at(-1) ?? 0) + PRESENTATION_REVIEW_PAUSE_MS))
    return () => timers.forEach(window.clearTimeout)
  }, [navigate, presentationDemo])

  if (!presentationDemo) return null
  const finished = completedStage >= PROCESSING_STAGES.length - 1
  return <section className="processing-page demo-processing-page">
    <span className="eyebrow"><Film size={15}/> Demo mode — simulated processing</span>
    <div className="processing-orbit"><span>{finished ? <Sparkles size={27}/> : <LoaderCircle size={27}/>}</span></div>
    <h1>Putting the pieces<br/><em>together.</em></h1>
    <p className="processing-lede">A presentation simulation is walking through the four stages. No transcription or visual AI is running.</p>
    <div className="demo-processing-video"><video src={presentationDemo.videoUrl} muted playsInline aria-label={`Selected video: ${presentationDemo.videoName}`}/><span><FileVideo2Icon/> {presentationDemo.videoName}</span></div>
    <ol className="stage-list">{PROCESSING_STAGES.map((stage, index) => {
      const state = presentationStageState(index, completedStage, PROCESSING_STAGES.length)
      const done = state === 'complete'
      const active = !finished && state === 'active'
      return <li key={stage} className={done ? 'stage-done' : active ? 'stage-active' : ''}><span className="stage-icon">{done ? <Check size={15}/> : active ? <LoaderCircle size={15}/> : <span>{String(index + 1).padStart(2, '0')}</span>}</span><span>{stage}</span>{active && <small>In progress</small>}{done && <small>Demo complete</small>}</li>
    })}</ol>
    <p className="demo-label">Presentation simulation · no backend job or inference request was made</p>
  </section>
}

function FileVideo2Icon() { return <Film size={14} aria-hidden="true"/> }
