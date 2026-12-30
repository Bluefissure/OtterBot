import { useRef, useState } from 'react'
import { Settings2, X } from 'lucide-react'
import { Button, IconButton } from '../components/ui/button'
import { Checkbox } from '../components/ui/checkbox'
import './huntWorlds.css'

export type World = { id: number; name: string; area: number }
const areas: Record<number, string> = { 1: '原陆行鸟', 6: '原莫古力', 7: '原猫小胖', 8: '原豆豆柴' }

export function HuntWorlds({ worlds, ids, busy, disabled, variant = 'button', onChange }: {
  worlds: World[]; ids: number[]; busy: boolean; disabled?: boolean; variant?: 'button' | 'field'
  onChange: (ids: number[]) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [draft, setDraft] = useState<Set<number> | null>(null)
  const first = worlds.find(w => w.id === ids[0])
  const summary = !first ? (busy ? '读取服务器…' : '服务器不可用')
    : ids.length > 1 ? `${first.name} 等 ${ids.length} 服`
    : first.name
  const groups = new Map<number, World[]>()
  if (draft) for (const world of worlds) {
    const group = groups.get(world.area)
    if (group) group.push(world)
    else groups.set(world.area, [world])
  }
  function apply() {
    if (!draft?.size || draft.size > 64) return
    onChange([...draft])
    dialog.current?.close()
  }
  return <>
    <Button className="hunt-world" data-slot={variant === 'field' ? 'dialog-trigger' : 'button'}
      aria-label="选择服务器" aria-description={summary}
      aria-haspopup="dialog" aria-expanded={!!draft} disabled={disabled || !first} onClick={() => {
        setDraft(new Set(ids))
        dialog.current?.showModal()
      }}>
      {variant === 'field'
        ? <><span>{summary}</span><Settings2 size={16} aria-hidden="true"/></>
        : <><Settings2 size={17} aria-hidden="true"/>选服<span>{summary}</span></>}
    </Button>
    <dialog ref={dialog} className="hunt-picker" aria-label="选择服务器" onClose={() => setDraft(null)}
      onKeyDown={event => {
        if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
          event.preventDefault()
          apply()
        }
      }}>
      <header><strong>选择服务器</strong>
        <Button variant="ghost" disabled={worlds.length > 64} onClick={() => setDraft(new Set(worlds.map(w => w.id)))}>全选</Button>
        <Button variant="ghost" onClick={() => setDraft(new Set())}>清空</Button>
        <IconButton aria-label="关闭" onClick={() => dialog.current?.close()}><X size={19}/></IconButton>
      </header>
      <div className="hunt-areas">
        {draft && [...groups].map(([area, group]) => {
          const name = areas[area] ?? '其他服务器'
          const selected = group.reduce((count, w) => count + Number(draft.has(w.id)), 0)
          const full = selected === group.length
          return <section key={area} aria-label={name}>
            <div className="hunt-area-title"><strong>{name}</strong>
              <span>{selected} / {group.length}</span>
              <Checkbox aria-label={`全选${name}`} checked={full} indeterminate={selected > 0 && !full}
                disabled={!full && draft.size + group.length - selected > 64}
                onChange={event => {
                  const next = new Set(draft)
                  for (const w of group) {
                    if (event.currentTarget.checked) next.add(w.id)
                    else next.delete(w.id)
                  }
                  setDraft(next)
                }}>全选</Checkbox>
            </div>
            <div className="hunt-world-grid">{group.map(w => {
              const checked = draft.has(w.id)
              return <Button key={w.id} aria-pressed={checked} disabled={!checked && draft.size >= 64}
                onClick={() => {
                  const next = new Set(draft)
                  if (checked) next.delete(w.id)
                  else next.add(w.id)
                  setDraft(next)
                }}>{w.name}</Button>
            })}</div>
          </section>
        })}
      </div>
      <footer>
        <span role="status">{draft?.size ? `已选 ${draft.size} 服` : '至少选择 1 服'}</span>
        <Button variant="ghost" onClick={() => dialog.current?.close()}>取消</Button>
        <Button variant="primary" className="hunt-apply" disabled={!draft?.size} onClick={apply}>确认</Button>
      </footer>
    </dialog>
  </>
}
