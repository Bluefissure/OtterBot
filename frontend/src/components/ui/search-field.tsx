import { useEffect, useRef, type ComponentPropsWithoutRef, type RefObject } from 'react'
import { Search, X } from 'lucide-react'
import './search-field.css'

type SearchFieldProps = {
  label: string
  placeholder?: string
  value: string
  onChange: (value: string) => void
  inputRef?: RefObject<HTMLInputElement | null>
  onClear?: () => void
  shortcut?: boolean
  inputProps?: Omit<ComponentPropsWithoutRef<'input'>, 'value' | 'onChange' | 'placeholder'>
}

export function SearchField({
  label, placeholder = label, value, onChange, onClear, shortcut = true, inputProps, inputRef,
}: SearchFieldProps) {
  const localInput = useRef<HTMLInputElement>(null)
  const input = inputRef ?? localInput
  useEffect(() => {
    if (!shortcut) return
    function focusSearch(event: KeyboardEvent) {
      if (event.defaultPrevented || event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey || event.isComposing ||
          (event.target instanceof Element && event.target.closest('input, textarea, select, dialog, [contenteditable], [role=combobox], [role=listbox]'))) return
      event.preventDefault()
      input.current?.focus()
    }
    window.addEventListener('keydown', focusSearch)
    return () => window.removeEventListener('keydown', focusSearch)
  }, [shortcut, input])

  function clear() {
    if (onClear) onClear()
    else onChange('')
    input.current?.focus()
  }

  return <div data-slot="search-field">
    <label>
      <Search size={17} aria-hidden="true"/>
      <input ref={input} aria-label={label} aria-keyshortcuts={shortcut ? '/' : undefined} placeholder={placeholder}
        maxLength={256} {...inputProps}
        value={value} onChange={event => onChange(event.target.value)}/>
      {shortcut && !value && <kbd aria-hidden="true">/</kbd>}
    </label>
    {value && !inputProps?.disabled && !inputProps?.readOnly &&
      <button type="button" aria-label="清空搜索" onClick={clear}>
        <X size={16} aria-hidden="true"/>
      </button>}
  </div>
}
