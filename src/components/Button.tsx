import type { ButtonHTMLAttributes, ReactNode } from 'react'
import { Link } from 'react-router-dom'
type Props = ButtonHTMLAttributes<HTMLButtonElement> & { children: ReactNode; to?: string; variant?: 'primary' | 'secondary' | 'text' }
export function Button({ children, to, variant = 'primary', className = '', ...props }: Props) {
  const classes = `button button-${variant} ${className}`
  return to ? <Link className={classes} to={to}>{children}</Link> : <button className={classes} {...props}>{children}</button>
}
