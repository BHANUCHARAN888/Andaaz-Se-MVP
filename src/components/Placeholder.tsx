import { ArrowLeft, Sparkles } from 'lucide-react'
import { Link } from 'react-router-dom'
export function Placeholder({ title }: { title: string }) { return <section className="placeholder"><span className="eyebrow"><Sparkles size={15}/> Coming into focus</span><h1>{title}</h1><p>This part of the Andaaz Se experience is taking shape. Your family recipes are right around the corner.</p><Link to="/" className="back-link"><ArrowLeft size={16}/> Back home</Link></section> }
