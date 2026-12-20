import { ArrowDown, ArrowRight, Languages, Play, Sparkles, Upload, WandSparkles } from 'lucide-react'
import { Button } from '../components/Button'

const steps = [
  { n: '01', icon: Upload, title: 'Share a family video', text: 'A simple clip from your kitchen is all we need.' },
  { n: '02', icon: Play, title: 'We listen & look', text: 'We connect the words with the moments that matter.' },
  { n: '03', icon: WandSparkles, title: 'Cook it your way', text: 'Get a friendly recipe that feels like being back home.' },
]

export function HomePage() {
  return <>
    <section className="hero">
      <div className="hero-copy">
        <span className="eyebrow"><Sparkles size={15}/> Every family has its own andaaz</span>
        <h1>Recipes that taste like <em>home.</em></h1>
        <p className="hero-lede">Turn your family cooking videos into easy recipes, with every familiar phrase and little cooking cue kept just the way it was.</p>
        <div className="hero-actions">
          <Button to="/demo/start">Upload cooking video <ArrowRight size={18}/></Button>
          <Button variant="secondary" to="/upload">Real processing (experimental) <Play size={16}/></Button>
          <a href="#how-it-works" className="quiet-link">See how it works <ArrowDown size={15}/></a>
        </div>
        <div className="trust-note"><span className="avatar-stack"><b>N</b><b>A</b><b>♡</b></span><span>Made to keep family recipes close</span></div>
      </div>
      <div className="hero-art">
        <img src="https://images.unsplash.com/photo-1556911220-e15b29be8c8f?auto=format&fit=crop&w=1300&q=85" alt="A warm, sunlit home kitchen"/>
        <div className="note-card"><span className="note-icon"><Play size={13} fill="currentColor"/></span><span><small>Illustrative example · not evidence</small><strong>“Thoda sa aur…”</strong></span><span className="sound-bars" aria-hidden="true"><i/><i/><i/><i/><i/><i/><i/><i/><i/></span></div>
        <div className="hero-stamp"><span>FAMILY<br/>RECIPES</span><span className="stamp-heart">♡</span></div>
      </div>
    </section>
    <section className="how-section section-wrap" id="how-it-works">
      <div className="section-heading"><span className="eyebrow">A little story, in three steps</span><h2>From their kitchen<br/><em>to yours.</em></h2></div>
      <div className="steps-grid">{steps.map(({ n, icon: Icon, title, text })=><article className="step" key={n}><div className="step-top"><span>{n}</span><Icon size={21}/></div><h3>{title}</h3><p>{text}</p></article>)}</div>
    </section>
    <section className="language-strip section-wrap">
      <div className="language-icon"><Languages size={22}/></div>
      <div><span className="eyebrow">Love speaks in every language</span><p>Telugu <i>·</i> Hindi <i>·</i> English <i>·</i> Mixed speech</p></div>
      <Button variant="secondary" to="/demo/start">Make your first recipe <ArrowRight size={17}/></Button>
    </section>
  </>
}
