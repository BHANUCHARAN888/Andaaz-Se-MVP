import { useEffect, useRef, useState, type DragEvent, type ChangeEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ArrowLeft, ArrowRight, Check, FileVideo2, Film, Upload, X } from 'lucide-react'
import { Button } from '../components/Button'
import { useVideoFlow } from '../context/VideoContext'
import { api, ApiError } from '../services/api'
const FALLBACK_MAX = 500 * 1024 * 1024
function formatSize(bytes: number) { return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} GB` : `${(bytes / 1024 ** 2).toFixed(1)} MB` }
function formatDuration(seconds?: number) { if (!seconds || !Number.isFinite(seconds)) return ''; return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}` }
export function UploadPage() {
  const { video, setVideo, guest, guestError, guestLoading, refreshGuest, activeRun, setActiveRun, setRecipeContext } = useVideoFlow(), inputRef = useRef<HTMLInputElement>(null), navigate = useNavigate()
  const [error, setError] = useState(''), [dragging, setDragging] = useState(false), [maxBytes, setMaxBytes] = useState(FALLBACK_MAX), [allowed, setAllowed] = useState<Record<string, string[]>>({ '.mp4':['video/mp4'], '.mov':['video/quicktime','video/x-quicktime','video/mp4'], '.webm':['video/webm'] }), [progress, setProgress] = useState<number | null>(null)
  const busy = progress !== null
  useEffect(() => { let live = true; api.capabilities().then(value => { if (live) { setMaxBytes(value.max_upload_bytes); setAllowed(Object.fromEntries(value.supported_video_types.map(item => [item.extension, item.mime_types]))) } }).catch(() => undefined); return () => { live = false } }, [])
  const choose = (file?: File) => {
    setError(''); if (!file) return
    const ext = `.${file.name.split('.').pop()?.toLowerCase() || ''}`, mimeTypes = allowed[ext]
    if (!mimeTypes || !mimeTypes.includes(file.type.toLowerCase())) { setError('This video format is not supported. Choose MP4, MOV or WebM with a supported video MIME type.'); return }
    if (file.size <= 0) { setError('This video file is empty. Choose another video.'); return }
    if (file.size > maxBytes) { setError(`This video is over the ${formatSize(maxBytes)} upload limit. Try a shorter or smaller clip.`); return }
    if (activeRun) { setActiveRun(null); setRecipeContext({ dishName:'',cookName:'',language:'English' }) }
    setVideo({ file, url: URL.createObjectURL(file) })
  }
  const onInput = (e: ChangeEvent<HTMLInputElement>) => { choose(e.target.files?.[0]); e.target.value = '' }
  const onDrop = (e: DragEvent<HTMLDivElement>) => { e.preventDefault(); setDragging(false); choose(e.dataTransfer.files[0]) }
  useEffect(() => { if (!video) return; const media = document.createElement('video'); media.preload = 'metadata'; media.src = video.url; media.onloadedmetadata = () => setVideo({ ...video, duration: media.duration }); return () => { media.onloadedmetadata = null } }, [video?.url])
  const continueToContext = async () => {
    if (!video || busy) return
    setError(''); setProgress(0)
    try {
      const currentGuest = guest ?? await refreshGuest()
      const existing = activeRun && !activeRun.job && activeRun.guestId === currentGuest.id && activeRun.upload.filename === video.file.name && activeRun.upload.size_bytes === video.file.size ? activeRun : null
      const upload = existing?.upload ?? await api.upload(video.file, currentGuest.id, setProgress)
      const context = existing?.context ?? { dishName:'', cookName:'', language:'English' as const }
      setActiveRun({ guestId: currentGuest.id, upload, job: null, context })
      const job = await api.createJob(upload.id, currentGuest.id)
      setActiveRun({ guestId: currentGuest.id, upload, job, context })
      navigate('/context')
    } catch (reason) { setProgress(null); setError(reason instanceof ApiError ? reason.message : 'The video could not be uploaded. Please try again.') }
  }
  return <section className="flow-page"><div className="flow-top"><span className="eyebrow">Real processing (experimental)</span><div className="progress"><span/></div></div><div className="flow-heading"><span className="flow-kicker"><Film size={17}/> Backend-powered experimental flow</span><h1>Bring us into<br/><em>your kitchen.</em></h1><p>Choose a video of someone in your family cooking. This route uses the configured backend providers and may fail when they are unavailable.</p></div><input ref={inputRef} type="file" accept=".mp4,.mov,.webm,video/mp4,video/quicktime,video/webm" aria-label="Choose a cooking video" tabIndex={-1} className="visually-hidden" onChange={onInput}/>{video ? <div className="selected-video"><div className="video-preview"><video src={video.url} controls playsInline aria-label={`Preview of ${video.file.name}`}/></div><div className="video-meta"><span className="file-icon"><FileVideo2 size={19}/></span><span className="file-details"><strong>{video.file.name}</strong><small>{formatSize(video.file.size)}{video.duration ? ` · ${formatDuration(video.duration)}` : ''}</small></span><span className="valid-check"><Check size={16}/></span><button className="icon-button" onClick={() => { setVideo(null); setActiveRun(null); if(inputRef.current) inputRef.current.value = '' }} aria-label="Remove video"><X size={18}/></button></div><button className="replace-link" onClick={() => inputRef.current?.click()}>Choose a different video</button></div> : activeRun && !activeRun.job ? <div className="video-summary"><span className="file-icon"><FileVideo2 size={19}/></span><span className="file-details"><strong>{activeRun.upload.filename}</strong><small>{formatSize(activeRun.upload.size_bytes)} · uploaded and ready to continue</small></span><Button variant="secondary" onClick={()=>navigate('/context')}>Continue</Button></div> : <div className={`drop-zone ${dragging ? 'is-dragging' : ''}`} onDragOver={(e) => { e.preventDefault(); setDragging(true) }} onDragLeave={() => setDragging(false)} onDrop={onDrop}><span className="upload-icon"><Upload size={24}/></span><h2>Drop a video right here</h2><p>or choose one from your device</p><Button variant="secondary" onClick={() => inputRef.current?.click()}>Choose a video</Button><small>MP4, MOV or WebM <span>·</span> up to {formatSize(maxBytes)}</small></div>}{error && <p className="form-error" role="alert">{error}</p>}{guestLoading && <p className="upload-progress" role="status">Checking the backend connection…</p>}{guestError && <div className="form-error" role="alert">{guestError} <button className="text-button" onClick={()=>void refreshGuest().catch(()=>undefined)}>Retry connection</button></div>}{progress !== null && <p className="upload-progress" role="status">{progress < 100 ? `Uploading video · ${progress}%` : 'Preparing your video for processing…'}</p>}<div className="flow-footer"><button className="back-link" onClick={() => navigate(-1)} disabled={busy}><ArrowLeft size={16}/> Back</button><Button onClick={continueToContext} disabled={!video || busy || guestLoading || !guest}>{busy ? 'Uploading…' : <>Continue <ArrowRight size={17}/></>}</Button></div><p className="privacy-note">Your video is uploaded to the Andaaz Se backend for local preprocessing and recipe generation.</p><p className="demo-entry-link">Prefer a no-AI presentation walkthrough? <Link to="/demo/start">Start demo mode</Link></p></section>
}
