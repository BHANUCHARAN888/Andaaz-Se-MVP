import { Link, NavLink } from 'react-router-dom'
import { Bookmark, Sprout } from 'lucide-react'
export function SiteHeader() { return <header className="site-header"><Link to="/" className="brand"><span className="brand-mark"><Sprout size={20}/></span><span>andaaz <i>se</i></span></Link><nav aria-label="Main navigation"><NavLink to="/demo/start">Upload video</NavLink><NavLink to="/saved" className="saved-link"><Bookmark size={16}/> Saved recipes</NavLink></nav></header> }
