import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import type { RecipeContext, VideoSelection } from '../types'
import type { Recipe } from '../types'
const SAVED_KEY = 'andaaz-se:saved-recipes'
function loadSaved(): Recipe[] { try { const value: unknown = JSON.parse(localStorage.getItem(SAVED_KEY) ?? '[]'); return Array.isArray(value) ? value as Recipe[] : [] } catch { return [] } }
interface State { video: VideoSelection | null; recipeContext: RecipeContext; savedRecipes: Recipe[]; setVideo: (v: VideoSelection | null) => void; setRecipeContext: (c: RecipeContext) => void; saveRecipe: (r: Recipe) => void }
const Context = createContext<State | null>(null)
export function VideoProvider({ children }: { children: ReactNode }) {
  const [video, setVideoState] = useState<VideoSelection | null>(null)
  const [recipeContext, setRecipeContext] = useState<RecipeContext>({ dishName: '', cookName: '', language: 'English' })
  const [savedRecipes, setSavedRecipes] = useState<Recipe[]>(loadSaved)
  const setVideo = (next: VideoSelection | null) => { setVideoState(current => { if (current?.url && current.url !== next?.url) URL.revokeObjectURL(current.url); return next }) }
  useEffect(() => () => { if (video?.url) URL.revokeObjectURL(video.url) }, [video?.url])
  const saveRecipe = (recipe: Recipe) => setSavedRecipes(current => { const next = [recipe, ...current.filter(item => item.id !== recipe.id)]; try { localStorage.setItem(SAVED_KEY, JSON.stringify(next)) } catch { /* Storage can be unavailable in private browsing. */ } return next })
  return <Context.Provider value={{ video, recipeContext, savedRecipes, setVideo, setRecipeContext, saveRecipe }}>{children}</Context.Provider>
}
export function useVideoFlow() { const value = useContext(Context); if (!value) throw new Error('useVideoFlow must be used inside VideoProvider'); return value }
