import { useImperativeHandle, useLayoutEffect, useRef, type ComponentPropsWithRef, type ReactNode } from 'react'
import './checkbox.css'

type CheckboxProps = Omit<ComponentPropsWithRef<'input'>, 'type' | 'children'> & {
  indeterminate?: boolean
  children?: ReactNode
}

export function Checkbox({ indeterminate = false, children, ref, ...props }: CheckboxProps) {
  const input = useRef<HTMLInputElement>(null)
  useImperativeHandle(ref, () => input.current!, [])
  // The mixed state is a DOM property, not an HTML attribute.
  useLayoutEffect(() => { input.current!.indeterminate = indeterminate }, [indeterminate])
  return <label data-slot="checkbox">
    <input {...props} type="checkbox" ref={input}/>
    {children}
  </label>
}
