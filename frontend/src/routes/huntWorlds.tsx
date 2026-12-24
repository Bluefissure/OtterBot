import { useRef, useState } from 'react'
import { Settings2, X } from 'lucide-react'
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
    <button type="button" className="hunt-world" data-slot={variant === 'field' ? 'dialog-trigger' : undefined}
      aria-label="选择服务器" aria-description={summary}
      aria-haspopup="dialog" aria-expanded={!!draft} disabled={disabled || !first} onClick={() => {
        setDraft(new Set(ids))
        dialog.current?.showModal()
      }}>
      {variant === 'field'
        ? <><span>{summary}</span><Settings2 size={16} aria-hidden="true"/></>
        : <><Settings2 size={17} aria-hidden="true"/>选服<span>{summary}</span></>}
    </button>
    <dialog ref={dialog} className="hunt-picker" aria-label="选择服务器" onClose={() => setDraft(null)}
      onKeyDown={event => {
        if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
          event.preventDefault()
          apply()
        }
      }}>
      <header><strong>选择服务器</strong>
        <button type="button" disabled={worlds.length > 64} onClick={() => setDraft(new Set(worlds.map(w => w.id)))}>全选</button>
        <button type="button" onClick={() => setDraft(new Set())}>清空</button>
        <button type="button" aria-label="关闭" onClick={() => dialog.current?.close()}><X size={19}/></button>
      </header>
      <div className="hunt-areas">
        {draft && [...groups].map(([area, group]) => {
          const name = areas[area] ?? '其他服务器'
          const selected = group.filter(w => draft.has(w.id)).length
          const full = selected === group.length
          const action = full ? '取消全选' : '全选'
          return <section key={area} aria-label={name}>
            <div className="hunt-area-title"><strong>{name}</strong>
              <span>{selected} / {group.length}</span>
              <button type="button" aria-label={`${action}${name}`} disabled={!full && draft.size + group.length - selected > 64}
                onClick={() => {
                  const next = new Set(draft)
                  for (const w of group) {
                    if (full) next.delete(w.id)
                    else next.add(w.id)
                  }
                  setDraft(next)
                }}>{action}</button>
            </div>
            <div className="hunt-world-grid">{group.map(w => {
              const checked = draft.has(w.id)
              return <button type="button" key={w.id} aria-pressed={checked} disabled={!checked && draft.size >= 64}
                onClick={() => {
                  const next = new Set(draft)
                  if (checked) next.delete(w.id)
                  else next.add(w.id)
                  setDraft(next)
                }}>{w.name}</button>
            })}</div>
          </section>
        })}
      </div>
      <footer>
        <span role="status">{draft?.size ? `已选 ${draft.size} 服` : '至少选择 1 服'}</span>
        <button type="button" onClick={() => dialog.current?.close()}>取消</button>
        <button type="button" className="hunt-apply" disabled={!draft?.size} onClick={apply}>确认</button>
      </footer>
    </dialog>
  </>
}
