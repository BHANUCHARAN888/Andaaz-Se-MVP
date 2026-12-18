import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import type { OutputLanguage, RecipeContext, VideoSelection } from '../types'
import { api, type Guest, type Job, type UploadRecord } from '../services/api'
import { createGuestResolver } from '../services/guestIdentity'

const GUEST_KEY = 'andaaz-se:guest-id'
const RUN_KEY = 'andaaz-se:active-run'
export interface ActiveRun { guestId: string; upload: UploadRecord; job: Job | null; context: RecipeContext }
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
  setActiveRun: (run: ActiveRun | null) => void; refreshGuest: (fallbackId?: string) => Promise<Guest>
}
const Context = createContext<State | null>(null)
export function VideoProvider({ children }: { children: ReactNode }) {
  const [video, setVideoState] = useState<VideoSelection | null>(null)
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
  useEffect(() => { void refreshGuest(activeRun?.guestId).catch(() => undefined) }, [refreshGuest, activeRun?.guestId])
  const setVideo = useCallback((next: VideoSelection | null) => setVideoState(current => { if (current?.url && current.url !== next?.url) URL.revokeObjectURL(current.url); return next }), [])
  useEffect(() => () => { if (video?.url) URL.revokeObjectURL(video.url) }, [video?.url])
  const setActiveRun = useCallback((run: ActiveRun | null) => { setRunState(run); try { if (run) sessionStorage.setItem(RUN_KEY, JSON.stringify(run)); else sessionStorage.removeItem(RUN_KEY) } catch { /* Keep the current tab usable if session storage is unavailable. */ }; if (run) setRecipeContext(run.context) }, [])
  const value = useMemo(() => ({ video, recipeContext, activeRun, guest, guestError, guestLoading, setVideo, setRecipeContext, setActiveRun, refreshGuest }), [video, recipeContext, activeRun, guest, guestError, guestLoading, setVideo, setActiveRun, refreshGuest])
  return <Context.Provider value={value}>{children}</Context.Provider>
}
export function useVideoFlow() { const value = useContext(Context); if (!value) throw new Error('useVideoFlow must be used inside VideoProvider'); return value }
export type { OutputLanguage }
