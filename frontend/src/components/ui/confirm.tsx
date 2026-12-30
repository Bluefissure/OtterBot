import { useCallback, useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Button } from './button'
import './confirm.css'

type Question = { title: string; description: string; action: string }

export function useConfirm() {
  const [question, setQuestion] = useState<Question | null>(null)
  const pending = useRef<((answer: boolean) => void) | null>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const id = useId()
  const confirm = useCallback((next: Question) => new Promise<boolean>(resolve => {
    if (pending.current) return resolve(false)
    pending.current = resolve
    setQuestion(next)
  }), [])

  useLayoutEffect(() => {
    if (question) dialog.current?.showModal()
  }, [question])
  useLayoutEffect(() => () => {
    pending.current?.(false)
    pending.current = null
  }, [])

  function finish(answer: boolean) {
    dialog.current?.close()
    pending.current?.(answer)
    pending.current = null
    setQuestion(null)
  }

  // Keep the native top layer and focus return, without inheriting enclosing form styles.
  const confirmation = question && createPortal(
    <dialog ref={dialog} data-slot="confirm" role="alertdialog" aria-labelledby={id} aria-describedby={`${id}-detail`}
      onCancel={event => { event.preventDefault(); finish(false) }}>
      <h2 id={id}>{question.title}</h2>
      <p id={`${id}-detail`}>{question.description}</p>
      <div>
        <Button onClick={() => finish(false)}>取消</Button>
        <Button variant="destructive" onClick={() => finish(true)}>{question.action}</Button>
      </div>
    </dialog>, document.querySelector('main') ?? document.body)
  return [confirm, confirmation] as const
}
