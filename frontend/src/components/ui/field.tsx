import type { ComponentPropsWithRef } from 'react'
import './field.css'

export function Input(props: ComponentPropsWithRef<'input'>) {
  return <input data-slot="input" {...props}/>
}

export function Textarea(props: ComponentPropsWithRef<'textarea'>) {
  return <textarea data-slot="textarea" {...props}/>
}
