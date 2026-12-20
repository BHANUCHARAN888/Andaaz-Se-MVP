import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useLocation } from 'react-router-dom'
import type { OutputLanguage, RecipeContext, VideoSelection } from '../types'
import { api, type Guest, type Job, type UploadRecord } from '../services/api'
import { createGuestResolver } from '../services/guestIdentity'
import { loadSavedPresentationDemo, persistPresentationDemo, PRESENTATION_SAMPLE_TRANSCRIPT, type SavedPresentationDemo } from '../services/presentationDemo'

const GUEST_KEY = 'andaaz-se:guest-id'
const RUN_KEY = 'andaaz-se:active-run'
export type TranscriptionMode = 'automatic' | 'manual'
export interface ActiveRun { guestId: string; upload: UploadRecord; job: Job | null; context: RecipeContext; transcriptionMode?: TranscriptionMode }
export interface PresentationDemoRun { id: string; videoName: string; videoUrl: string; transcriptText: string }
const guestStorage = {
  getItem: (key: string) => window.localStorage.getItem(key),
  setItem: (key: string, value: string) => window.localStorage.setItem(key, value),
  removeItem: (key: string) => window.localStorage.removeItem(key),
}
const ensureGuest = createGuestResolver(api, guestStorage, GUEST_KEY)
function loadRun(): ActiveRun | null { try { return JSON.parse(sessionStorage.getItem(RUN_KEY) ?? 'null') as ActiveRun | null } catch { return null } }
interface State {
  video: VideoSelection | null; recipeContext: RecipeContext; activeRun: ActiveRun | null; guest: Guest | null; guestError: string; guestLoading: boolean;
  setVideo: (video: VideoSelection | null) => void; setRecipeContext: (context: RecipeContext) => void;
  setActiveRun: (run: ActiveRun | null) => void; refreshGuest: (fallbackId?: string) => Promise<Guest>;
  manualTranscript: string; setManualTranscript: (text: string) => void
  presentationDemo: PresentationDemoRun | null
  savedPresentationDemo: SavedPresentationDemo | null
  startPresentationDemo: (video: VideoSelection) => void
  setPresentationDemoTranscript: (text: string) => void
  savePresentationDemo: () => SavedPresentationDemo
}
const Context = createContext<State | null>(null)
export function VideoProvider({ children }: { children: ReactNode }) {
  const location = useLocation()
  const [video, setVideoState] = useState<VideoSelection | null>(null)
  const [manualTranscript, setManualTranscript] = useState('')
  const [presentationDemo, setPresentationDemo] = useState<PresentationDemoRun | null>(null)
  const [savedPresentationDemo, setSavedPresentationDemo] = useState<SavedPresentationDemo | null>(() => {
    try { return loadSavedPresentationDemo() } catch { return null }
  })
  const [activeRun, setRunState] = useState<ActiveRun | null>(loadRun)
  const [recipeContext, setRecipeContext] = useState<RecipeContext>(() => activeRun?.context ?? { dishName: '', cookName: '', language: 'English' })
  const [guest, setGuest] = useState<Guest | null>(null), [guestError, setGuestError] = useState(''), [guestLoading, setGuestLoading] = useState(true)
  const refreshGuest = useCallback(async (fallbackId?: string) => {
    setGuestLoading(true)
    try {
      setGuestError('')
      await api.health()
      const result = await ensureGuest(fallbackId)
      setGuest(result)
      setRunState(current => {
        if (!current || current.guestId === result.id) return current
        const updated = { ...current, guestId: result.id }
        try { sessionStorage.setItem(RUN_KEY, JSON.stringify(updated)) } catch { /* In-memory session remains usable. */ }
        return updated
      })
      return result
    } catch (error) { setGuest(null); const message = error instanceof Error ? error.message : 'Could not connect to the backend.'; setGuestError(message); throw error }
    finally { setGuestLoading(false) }
  }, [])
  useEffect(() => {
    if (location.pathname === '/' || location.pathname.startsWith('/demo/')) { setGuestLoading(false); return }
    void refreshGuest(activeRun?.guestId).catch(() => undefined)
  }, [refreshGuest, activeRun?.guestId, location.pathname])
  const setVideo = useCallback((next: VideoSelection | null) => setVideoState(current => { if (current?.url && current.url !== next?.url) URL.revokeObjectURL(current.url); return next }), [])
  useEffect(() => () => { if (video?.url) URL.revokeObjectURL(video.url) }, [video?.url])
  const setActiveRun = useCallback((run: ActiveRun | null) => { if (!run) setManualTranscript(''); setRunState(run); try { if (run) sessionStorage.setItem(RUN_KEY, JSON.stringify(run)); else sessionStorage.removeItem(RUN_KEY) } catch { /* Keep the current tab usable if session storage is unavailable. */ }; if (run) setRecipeContext(run.context) }, [])
  const startPresentationDemo = useCallback((selected: VideoSelection) => {
    const id = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`
    setPresentationDemo({ id, videoName: selected.file.name, videoUrl: selected.url, transcriptText: PRESENTATION_SAMPLE_TRANSCRIPT })
  }, [])
  const setPresentationDemoTranscript = useCallback((text: string) => {
    setPresentationDemo(current => current ? { ...current, transcriptText: text } : current)
  }, [])
  const savePresentationDemo = useCallback(() => {
    if (!presentationDemo) throw new Error('Start a new presentation demo before saving.')
    const saved = persistPresentationDemo({ id: presentationDemo.id, videoName: presentationDemo.videoName,
      transcript: presentationDemo.transcriptText,
      transcriptEdited: presentationDemo.transcriptText !== PRESENTATION_SAMPLE_TRANSCRIPT })
    setSavedPresentationDemo(saved)
    return saved
  }, [presentationDemo])
  const value = useMemo(() => ({ video, recipeContext, activeRun, guest, guestError, guestLoading, setVideo, setRecipeContext, setActiveRun, refreshGuest, manualTranscript, setManualTranscript, presentationDemo, savedPresentationDemo, startPresentationDemo, setPresentationDemoTranscript, savePresentationDemo }), [video, recipeContext, activeRun, guest, guestError, guestLoading, setVideo, setActiveRun, refreshGuest, manualTranscript, presentationDemo, savedPresentationDemo, startPresentationDemo, setPresentationDemoTranscript, savePresentationDemo])
  return <Context.Provider value={value}>{children}</Context.Provider>
}
export function useVideoFlow() { const value = useContext(Context); if (!value) throw new Error('useVideoFlow must be used inside VideoProvider'); return value }
export type { OutputLanguage }
