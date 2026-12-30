// Adapted from shadcn/ui Select (new-york-v4, MIT) for the site's CSS themes.
import { useRef, useState } from 'react'
import * as Select from '@radix-ui/react-select'
import { Check, ChevronDown, ChevronUp } from 'lucide-react'
import './select.css'

type ChoiceProps = {
  label: string
  options: readonly { value: string; label: string; disabled?: boolean }[]
  value?: string
  defaultValue?: string
  onChange?: (value: string) => void
  disabled?: boolean
  name?: string
  className?: string
}

// Radix reserves the empty string for clearing. The clock uses it as an actual option.
const encode = (value: string) => `item:${value}`

export function Choice({ label, options, value, defaultValue, onChange, disabled, name, className }: ChoiceProps) {
  const [local, setLocal] = useState(defaultValue ?? options[0]?.value ?? '')
  const current = value ?? local
  const trigger = useRef<HTMLButtonElement>(null)
  const [portal, setPortal] = useState<HTMLElement | null>(null)
  return <Select.Root value={encode(current)} disabled={disabled || !options.length}
    onOpenChange={open => { if (open) setPortal(trigger.current?.closest<HTMLElement>('dialog, main') ?? null) }}
    onValueChange={raw => {
      const next = raw.slice(5)
      if (value === undefined) setLocal(next)
      onChange?.(next)
    }}>
    {name && <input type="hidden" name={name} value={current} disabled={disabled || !options.length} />}
    <Select.Trigger ref={trigger} data-slot="select-trigger" className={className} aria-label={label}>
      <Select.Value data-slot="select-value" />
      <Select.Icon asChild><ChevronDown size={16} /></Select.Icon>
    </Select.Trigger>
    <Select.Portal container={portal}>
      <Select.Content data-slot="select-content" position="popper" align="start" sideOffset={5} collisionPadding={10}>
        <Select.ScrollUpButton><ChevronUp size={16} /></Select.ScrollUpButton>
        <Select.Viewport>
          {options.map(option => <Select.Item key={option.value} value={encode(option.value)}
            disabled={option.disabled} data-slot="select-item" textValue={option.label}>
            <Select.ItemText>{option.label}</Select.ItemText>
            <Select.ItemIndicator><Check size={16} /></Select.ItemIndicator>
          </Select.Item>)}
        </Select.Viewport>
        <Select.ScrollDownButton><ChevronDown size={16} /></Select.ScrollDownButton>
      </Select.Content>
    </Select.Portal>
  </Select.Root>
}
