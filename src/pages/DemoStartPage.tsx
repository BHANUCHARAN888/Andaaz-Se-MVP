import { useRef, useState, type ChangeEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ArrowLeft, ArrowRight, FileVideo2, Film, Play, Upload } from 'lucide-react'
import { Button } from '../components/Button'
import { useVideoFlow } from '../context/VideoContext'
import { validateDemoVideo } from '../services/presentationDemo'
import type { VideoSelection } from '../types'

function sizeLabel(bytes: number) { return `${(bytes / 1024 ** 2).toFixed(1)} MB` }

export function DemoStartPage() {
  const { setVideo, startPresentationDemo, savedPresentationDemo } = useVideoFlow()
  const navigate = useNavigate()
  const input = useRef<HTMLInputElement>(null)
  const [selected, setSelected] = useState<VideoSelection | null>(null)
  const [error, setError] = useState('')

  const choose = (file?: File) => {
    setError('')
    if (!file) return
    const validation = validateDemoVideo(file)
    if (validation) { setVideo(null); setSelected(null); setError(validation); return }
    const selection = { file, url: URL.createObjectURL(file) }
    setVideo(selection)
    setSelected(selection)
  }
  const onChange = (event: ChangeEvent<HTMLInputElement>) => {
    choose(event.target.files?.[0])
    event.target.value = ''
  }
  const begin = () => {
    if (!selected) return
    startPresentationDemo(selected)
    navigate('/demo/processing')
  }

  return <section className="flow-page demo-start-page">
    <div className="flow-top"><span className="eyebrow"><Film size={14}/> Presentation demo</span><div className="progress"><span/></div></div>
    <div className="flow-heading"><span className="flow-kicker"><Play size={16}/> A local, presentation-ready walkthrough</span><h1>Show how it<br/><em>comes together.</em></h1><p>Choose a cooking video from this device. The demo keeps the video local and simulates the journey without calling AI services or creating backend records.</p></div>
    <input ref={input} type="file" accept=".mp4,.mov,.webm,video/mp4,video/quicktime,video/webm" aria-label="Choose a local cooking video for the presentation demo" className="visually-hidden" onChange={onChange}/>
    {selected ? <div className="demo-selected-video"><video src={selected.url} controls playsInline aria-label={`Local preview of ${selected.file.name}`}/><div className="demo-file-line"><FileVideo2 size={19}/><span><strong>{selected.file.name}</strong><small>{sizeLabel(selected.file.size)} · selected locally</small></span></div><button className="replace-link" onClick={() => input.current?.click()}>Choose a different video</button></div> : <div className="drop-zone demo-drop-zone"><span className="upload-icon"><Upload size={23}/></span><h2>Select your cooking video</h2><p>Choose a local MP4, MOV or WebM file</p><Button variant="secondary" onClick={() => input.current?.click()}>Choose a video</Button><small>Up to 500 MB · stays in this browser session</small></div>}
    {error && <p className="form-error" role="alert">{error}</p>}
    <div className="demo-simulation-note"><span aria-hidden="true">✦</span><p><strong>Demo mode — simulated processing.</strong> The sample transcript is not extracted from your video, and no visual understanding is claimed.</p></div>
    <div className="flow-footer"><Link to="/" className="back-link"><ArrowLeft size={16}/> Back home</Link><Button onClick={begin} disabled={!selected}>Begin demo <ArrowRight size={17}/></Button></div>
    {savedPresentationDemo && <p className="demo-saved-link"><Link to="/demo/saved">View the last saved demo result</Link></p>}
    <p className="demo-saved-link">Need backend-powered processing? <Link to="/upload">Real processing (experimental)</Link></p>
  </section>
}
