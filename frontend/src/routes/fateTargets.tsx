import { useMemo, useRef, useState } from 'react'
import { ListFilter, X } from 'lucide-react'
import { Button, IconButton } from '../components/ui/button'
import type { Entry } from './fateData'
import './huntWorlds.css'

export function Targets({ entries, ids, choose }: { entries: Entry[]; ids?: number[]; choose: (ids?: number[]) => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [draft, setDraft] = useState<Set<number> | null>(null)
  const targets = useMemo(() => [...new Map(entries.map(entry => [entry.target_id, entry])).values()], [entries])
  const allIds = useMemo(() => targets.map(t => t.target_id), [targets])
  return <>
    <Button className="fate-choose" aria-haspopup="dialog" aria-expanded={!!draft} onClick={() => {
      setDraft(new Set(ids ?? allIds))
      dialog.current?.showModal()
    }}><ListFilter size={17}/>{ids ? `已选 ${ids.length} 类` : '全部目标'}</Button>
    <dialog ref={dialog} className="hunt-picker fate-picker" aria-label="选择特殊 FATE" onClose={() => setDraft(null)}>
      <header><strong>选择目标</strong>
        <Button variant="ghost" onClick={() => setDraft(new Set(allIds))}>全选</Button>
        <Button variant="ghost" onClick={() => setDraft(new Set())}>清空</Button>
        <IconButton aria-label="关闭" onClick={() => dialog.current?.close()}><X size={19}/></IconButton>
      </header>
      <div className="hunt-areas">
        <p>每个目标包含全部阶段和变体，通知只提醒最终战。</p>
        <div className="hunt-world-grid">{draft && targets.map(t => <Button key={t.target_id} aria-pressed={draft.has(t.target_id)}
          onClick={() => {
            const next = new Set(draft)
            if (next.has(t.target_id)) next.delete(t.target_id)
            else next.add(t.target_id)
            setDraft(next)
          }}><span>{t.version}</span><strong>{t.nickname}</strong></Button>)}</div>
      </div>
      <footer><span role="status">{draft?.size ? `已选 ${draft.size} 类` : '至少选择 1 类'}</span>
        <Button variant="ghost" onClick={() => dialog.current?.close()}>取消</Button>
        <Button variant="primary" className="hunt-apply" disabled={!draft?.size} onClick={() => {
          if (!draft?.size) return
          choose(draft.size === targets.length ? undefined : [...draft])
          dialog.current?.close()
        }}>确认</Button>
      </footer>
    </dialog>
  </>
}
