import type { ReactNode } from 'react'
import './toggle-group.css'

type ToggleGroupProps<T extends string> = {
  label: string
  options: readonly T[]
  value: T
  onChange: (value: T) => void
  children: (value: T, index: number) => ReactNode
}

export function ToggleGroup<T extends string>({ label, options, value, onChange, children }: ToggleGroupProps<T>) {
  return <div role="group" aria-label={label} data-slot="toggle-group">
    {options.map((option, index) => <button key={option} type="button" data-slot="toggle-item"
      aria-pressed={value === option} onClick={() => onChange(option)}>{children(option, index)}</button>)}
  </div>
}
