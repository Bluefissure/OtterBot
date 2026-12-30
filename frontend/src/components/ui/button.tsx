import type { ComponentPropsWithRef, ReactElement } from 'react'
import './button.css'

type ButtonProps = ComponentPropsWithRef<'button'> & {
  variant?: 'primary' | 'outline' | 'ghost' | 'destructive'
}

export function Button({ type = 'button', variant = 'outline', ...props }: ButtonProps) {
  return <button type={type} data-slot="button" data-variant={variant} {...props}/>
}

type IconButtonProps = ButtonProps & { 'aria-label': string; children: ReactElement }

export function IconButton({ variant = 'ghost', ...props }: IconButtonProps) {
  return <Button variant={variant} data-icon-only="" {...props}/>
}
