import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ArrowRight, Bookmark, Clock3, Search, Sparkles } from 'lucide-react'
import { Button } from '../components/Button'
import { useVideoFlow } from '../context/VideoContext'

export function SavedPage() {
  const { savedRecipes } = useVideoFlow(), [query,setQuery] = useState('')
  const recipes = savedRecipes.filter(recipe=>recipe.title.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()))
  return <section className="saved-page"><div className="saved-heading"><span className="eyebrow"><Bookmark size={15}/> Your little recipe box</span><h1>Saved with <em>love.</em></h1><p>Recipes made from the voices and hands you know best.</p></div>{savedRecipes.length>0&&<label className="saved-search"><Search size={18}/><input value={query} onChange={event=>setQuery(event.target.value)} placeholder="Search your recipes" aria-label="Search saved recipes"/></label>}{savedRecipes.length===0?<div className="saved-empty"><div className="empty-mark"><Sparkles size={23}/></div><h2>Your recipe box is waiting.</h2><p>Save a recipe from your kitchen story and it will be here whenever you need a little reminder.</p><Button to="/upload">Upload a cooking video <ArrowRight size={17}/></Button></div>:recipes.length===0?<div className="saved-empty compact-empty"><h2>No recipe by that name yet.</h2><p>Try searching with another word.</p></div>:<div className="saved-grid">{recipes.map(recipe=><Link className="saved-card" key={recipe.id} to={`/recipes/${recipe.id}`}><div className="saved-card-photo" style={{backgroundImage:`url(${recipe.image})`}}><span><Bookmark size={14} fill="currentColor"/> Saved</span></div><div className="saved-card-copy"><span className="eyebrow">From {recipe.cookName || 'your family'}</span><h2>{recipe.title}</h2><p>{recipe.description}</p><div><span><Clock3 size={14}/>{recipe.duration}</span><span>Open recipe <ArrowRight size={14}/></span></div></div></Link>)}</div>}</section>
}
