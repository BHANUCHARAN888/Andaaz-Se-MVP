import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { AlertCircle, Check, LoaderCircle, Sparkles } from 'lucide-react'
import { useVideoFlow } from '../context/VideoContext'
import { api, type Capabilities, type Job, type Pipeline } from '../services/api'
import { describeProcessingProviders } from '../services/providerStatus'
import {
  PROCESSING_STAGES,
  executeProcessingRetry,
  runProcessingFlow,
  stageIndex,
  visualStagePresentation,
} from '../services/processingFlow'
import { Button } from '../components/Button'

export function ProcessingPage() {
  const { id = '' } = useParams(), navigate = useNavigate(), { activeRun, setActiveRun, refreshGuest, manualTranscript } = useVideoFlow()
  const [job, setJob] = useState<Job>(), [pipeline, setPipeline] = useState<Pipeline>(), [capabilities, setCapabilities] = useState<Capabilities>(), [error, setError] = useState(''), [attempt, setAttempt] = useState(0), [busy, setBusy] = useState(true)
  const runSequenceRef = useRef(0)
  const navigatedRef = useRef(false)
  const context = activeRun?.context

  useEffect(() => {
    navigatedRef.current = false
  }, [id])

  const retry = useCallback(async () => {
    if (!activeRun) return
    setError(''); setBusy(true)
    try {
      await executeProcessingRetry({
        jobId: id,
        guestId: activeRun.guestId,
        jobStatus: job?.status,
        pipelineStatus: pipeline?.status,
        context: activeRun.context,
        deps: {
          refreshGuest,
          retryJob: api.retryJob,
          startPipeline: api.startPipeline,
        },
        callbacks: {
          onJobRetried: retried => { setJob(retried); setPipeline(undefined) },
          onPipelineRetried: retried => { setPipeline(retried) },
        },
      })
      setAttempt(value => value + 1)
    } catch (reason) {
      setBusy(false)
      setError(reason instanceof Error ? reason.message : 'Could not retry processing.')
    }
  }, [activeRun, job?.status, pipeline?.status, id, refreshGuest])

  useEffect(() => {
    let active = true
    void api.capabilities().then(value => {
      if (active) setCapabilities(value)
    }).catch(() => undefined)
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (!activeRun || !activeRun.job || activeRun.job.id !== id) { navigate('/upload', { replace: true }); return }
    const controller = new AbortController(), signal = controller.signal
    const sequence = ++runSequenceRef.current
    let live = true
    const isCurrent = () => live && !signal.aborted && runSequenceRef.current === sequence
    const run = async () => {
      setBusy(true); setError('')
      try {
        await runProcessingFlow({
          jobId: id,
          guestId: activeRun.guestId,
          context: activeRun.context,
          transcriptionMode: activeRun.transcriptionMode,
          manualTranscript,
          signal,
          deps: {
            refreshGuest,
            getJob: api.getJob,
            getPipeline: api.getPipeline,
            startPipeline: api.startPipeline,
            submitManualTranscript: api.submitManualTranscript,
          },
          callbacks: {
            isCurrent,
            onJob: nextJob => setJob(previous =>
              previous?.status === nextJob.status && previous.error_message === nextJob.error_message
                ? previous : nextJob),
            onPipeline: nextPipeline => setPipeline(previous =>
              previous?.status === nextPipeline.status && previous.stage === nextPipeline.stage &&
              previous.failed_stage === nextPipeline.failed_stage && previous.error_details === nextPipeline.error_details &&
              previous.recipe_id === nextPipeline.recipe_id ? previous : nextPipeline),
            onCompleted: completedPipeline => {
              setPipeline(completedPipeline)
              setBusy(false)
            },
            onNavigate: recipeId => {
              if (navigatedRef.current) return
              navigatedRef.current = true
              const updatedRun = { ...activeRun, context: context! }
              setActiveRun(updatedRun)
              navigate(`/recipes/${recipeId}`, { replace: true })
            },
            onFailure: message => {
              setError(message)
              setBusy(false)
            },
          },
        })
      } catch (reason) {
        if (isCurrent()) {
          setError(reason instanceof Error ? reason.message : 'Could not check processing status.')
          setBusy(false)
        }
      }
    }
    void run()
    return () => { live = false; controller.abort() }
  }, [id, activeRun?.job?.id, activeRun?.guestId, attempt, navigate, setActiveRun, refreshGuest, manualTranscript, activeRun?.transcriptionMode])

  const current = stageIndex(job, pipeline)
  const completed = pipeline?.status === 'completed' && !error
  const visual = visualStagePresentation(pipeline)
  return <section className="processing-page"><span className="eyebrow"><Sparkles size={15}/> Your recipe is taking shape</span><div className="processing-orbit"><span>{busy ? <LoaderCircle size={27}/> : <Sparkles size={27}/>}</span></div><h1>Putting the pieces<br/><em>together.</em></h1><p className="processing-lede">Andaaz Se is processing this video through its backend pipeline. Each step below reflects the status confirmed by the server.</p>{job?.status === 'completed' && !pipeline && busy && <p className="page-status" role="status">Video preparation is complete. Starting the recipe pipeline…</p>}{completed && <p className="page-status" role="status">{pipeline?.partial_completion ? pipeline.visual_analysis_mode === 'frames_only' ? 'Recipe ready from transcript evidence. Frames were sampled without semantic analysis.' : 'Recipe ready from transcript evidence. Visual analysis was unavailable.' : 'All processing stages complete. Opening your recipe…'}</p>}<ol className="stage-list">{PROCESSING_STAGES.map((name, index) => {
    const isVisual = index === 2
    const unavailable = isVisual && visual.kind === 'unavailable'
    const framesOnly = isVisual && visual.kind === 'frames_only'
    const stageName = isVisual ? visual.label : name
    return <li key={name} className={unavailable ? 'stage-unavailable' : index < current ? 'stage-done' : index === current && busy ? 'stage-active' : ''}><span className="stage-icon">{unavailable ? <AlertCircle size={15}/> : index < current ? <Check size={15}/> : index === current && busy ? <LoaderCircle size={15}/> : <span>{String(index + 1).padStart(2, '0')}</span>}</span><span>{stageName}</span>{unavailable && <small>{visual.detail}</small>}{framesOnly && <small>{visual.detail}</small>}{index === current && busy && <small>In progress</small>}</li>
  })}</ol>{error && <div className="processing-error" role="alert"><AlertCircle size={18}/><div><strong>Processing needs attention.</strong><p>{error}</p><Button onClick={() => void retry()}>Retry processing</Button>{activeRun?.transcriptionMode === 'manual' && !pipeline && <button className="text-button" onClick={() => navigate('/context')}>Edit transcript</button>}</div></div>}<p className="demo-label">{describeProcessingProviders(capabilities)}</p></section>
}
