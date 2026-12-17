import { Route, Routes } from 'react-router-dom'
import { VideoProvider } from './context/VideoContext'
import { SiteLayout } from './components/SiteLayout'
import { HomePage } from './pages/HomePage'
import { UploadPage } from './pages/UploadPage'
import { ContextPage } from './pages/ContextPage'
import { ProcessingPage } from './pages/ProcessingPage'
import { RecipePage } from './pages/RecipePage'
import { SavedPage } from './pages/SavedPage'
import { Placeholder } from './components/Placeholder'
function App() { return <VideoProvider><SiteLayout><Routes><Route path="/" element={<HomePage />} /><Route path="/upload" element={<UploadPage />} /><Route path="/context" element={<ContextPage />} /><Route path="/processing/:id" element={<ProcessingPage />} /><Route path="/recipes/:id" element={<RecipePage />} /><Route path="/saved" element={<SavedPage />} /><Route path="*" element={<Placeholder title="Page not found" />} /></Routes></SiteLayout></VideoProvider> }
export default App
