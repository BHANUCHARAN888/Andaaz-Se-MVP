import { ArrowUpRight, Clock3 } from 'lucide-react'
import { Link } from 'react-router-dom'
import { sampleRecipe } from '../data/recipe'
export function RecipeCard() { return <Link to={`/recipes/${sampleRecipe.id}`} className="recipe-card"><div className="recipe-image" style={{ backgroundImage: `url(${sampleRecipe.image})` }}><span className="image-label">A family favourite</span><span className="image-arrow"><ArrowUpRight size={18}/></span></div><div className="recipe-card-copy"><div className="recipe-title"><h3>{sampleRecipe.title}</h3><span className="duration"><Clock3 size={15}/>{sampleRecipe.duration}</span></div><p>Made just like {sampleRecipe.cookName} makes it</p><blockquote>“Thoda sa” — a little, just as she said.</blockquote></div></Link> }
