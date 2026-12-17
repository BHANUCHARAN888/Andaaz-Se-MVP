import type { ReactNode } from 'react'
import { SiteHeader } from './SiteHeader'
export function SiteLayout({ children }: { children: ReactNode }) { return <><SiteHeader/><main>{children}</main><footer className="footer"><span>Andaaz Se</span><span>Made with love, and a little andaaz.</span></footer></> }
