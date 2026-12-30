import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Choice } from '../components/ui/select'
import { HuntWorlds, type World } from './huntWorlds'

type Fate = { target_id: number; version: string; nickname: string; name: string; zone: string; final: boolean }
type Target = { id: string | number; label: string; stages: Fate[]; ids: number[] }
type Scope = { kind: 'hunt' | 'fate'; worlds: World[]; targets: Target[] }
type Delta = { previous_world_ids: number[]; world_ids: number[] }
export type Batch = { kind: 'hunt'; changes: (Delta & { rank: string })[] }
  | { kind: 'fate'; changes: (Delta & { target_id: number })[] }
export type OptIns = {
  subscriptions: { rank: string; world_id: number }[]
  fate_subscriptions: { target_id: number; world_id: number }[]
}
export type Catalog = {
  worlds: World[]; ranks: string[]; versions?: Record<string, string>
  fate_worlds: World[]; fate_catalog: Fate[]
}

type Props = { group: OptIns; directory: Catalog; busy: boolean; save: (batch: Batch) => Promise<string> }

function scopes(group: OptIns, directory: Catalog): Scope[] {
  const hunt = new Map<string, Target>()
  const fate = new Map<number, Target>()
  const level = (t: Target) => t.id === 'S' ? Infinity : parseInt(String(t.id), 10) || 0
  function rankTarget(rank: string) {
    const version = directory.versions?.[rank.slice(0, -1)]
    const label = rank === 'S' ? '全部 S 级' : version ? `${version} 版本 S 级` : rank
    if (!hunt.has(rank)) hunt.set(rank, { id: rank, label, stages: [], ids: [] })
    return hunt.get(rank)!
  }
  for (const rank of directory.ranks) rankTarget(rank)
  for (const sub of group.subscriptions) rankTarget(sub.rank).ids.push(sub.world_id)
  for (const stage of directory.fate_catalog) {
    const id = stage.target_id
    if (!fate.has(id)) fate.set(id, { id, label: stage.nickname, stages: [], ids: [] })
    fate.get(id)!.stages.push(stage)
  }
  for (const { target_id: id, world_id } of group.fate_subscriptions) {
    if (!fate.has(id)) fate.set(id, { id, label: `目标 #${id}`, stages: [], ids: [] })
    fate.get(id)!.ids.push(world_id)
  }
  return [
    { kind: 'hunt', targets: [...hunt.values()].sort((a, b) => level(b) - level(a)), worlds: directory.worlds },
    { kind: 'fate', targets: [...fate.values()].sort((a, b) => Number(b.stages[0]?.version ?? 0) - Number(a.stages[0]?.version ?? 0)), worlds: directory.fate_worlds },
  ]
}

// Group targets, not individual (target, world) pairs: overlaps are not equivalent.
function aggregate(targets: Target[]) {
  const rows = new Map<string, Target[]>()
  for (const target of targets) {
    if (!target.ids.length) continue
    const key = [...target.ids].sort((a, b) => a - b).join(',')
    if (!rows.has(key)) rows.set(key, [])
    rows.get(key)!.push(target)
  }
  return [...rows.entries()]
}

function worldNames(worlds: World[], ids: number[]) {
  return ids.map(id => worlds.find(w => w.id === id)?.name ?? `服务器 #${id}`).join('、')
}

function title(target: Target) {
  return target.stages.length ? `${target.stages[0].version} ${target.label}` : target.label
}

type Draft = { scope: Scope; initial: Target[]; remove: boolean }
const versionKey = 'group-fate-version'

function Editor({ draft, busy, save, close }: {
  draft: Draft; busy: boolean; save: Props['save']; close: () => void
}) {
  const { scope: { kind, worlds, targets }, initial } = draft
  const dialog = useRef<HTMLDialogElement>(null)
  const [review, setReview] = useState(draft.remove)
  const [error, setError] = useState('')
  const [subscriptions, setSubscriptions] = useState(() => new Map(targets.map(t =>
    [t.id, new Set(draft.remove && initial.includes(t) ? [] : t.ids)])))
  const [ids, setIds] = useState(() => {
    const first = initial[0] ?? targets.find(t => t.ids.length)
    const current = first?.ids.filter(id => worlds.some(w => w.id === id)).slice(0, 64)
    return current?.length ? current : worlds.slice(0, 1).map(w => w.id)
  })
  const [query, setQuery] = useState('')
  const versions = [...new Set(targets.flatMap(t => t.stages.map(s => s.version)))]
  const [version, setVersion] = useState(() => {
    if (kind !== 'fate' || initial.length) return ''
    try {
      const saved = localStorage.getItem(versionKey)
      return saved && versions.includes(saved) ? saved : ''
    } catch { return '' }
  })
  const visible = targets.filter(t => {
    if (version && t.stages[0]?.version !== version) return false
    const text = [t.label, ...t.stages.flatMap(s => [s.name, s.zone])].join(' ')
    return text.toLowerCase().includes(query.trim().toLowerCase())
  })
  function count(target: Target) {
    const selected = subscriptions.get(target.id)!
    return ids.reduce((n, id) => n + Number(selected.has(id)), 0)
  }
  const all = visible.length > 0 && visible.every(t => count(t) === ids.length)
  function toggle(items: Target[], checked: boolean) {
    const next = new Map(subscriptions)
    for (const t of items) {
      const selected = new Set(next.get(t.id))
      for (const id of ids) {
        if (checked) selected.add(id)
        else selected.delete(id)
      }
      next.set(t.id, selected)
    }
    setSubscriptions(next)
  }
  const changes = targets.flatMap(target => {
    const after = subscriptions.get(target.id)!
    if (target.ids.length === after.size && target.ids.every(id => after.has(id))) return []
    return [{ target, previous_world_ids: target.ids, world_ids: [...after] }]
  })
  const oversized = changes.some(({ world_ids, previous_world_ids }) =>
    world_ids.length > 64 && world_ids.some(id => !previous_world_ids.includes(id)))
  async function submit() {
    const result = await save(kind === 'hunt'
      ? { kind, changes: changes.map(({ target, ...delta }) => ({ rank: String(target.id), ...delta })) }
      : { kind, changes: changes.map(({ target, ...delta }) => ({ target_id: Number(target.id), ...delta })) })
    if (result) setError(result)
    else close()
  }
  useLayoutEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])
  useEffect(() => {
    dialog.current?.querySelector('h3')?.focus()
  }, [review])
  return <dialog ref={dialog} className="group-editor" aria-labelledby="group-editor-heading"
    onCancel={event => {
      if (event.target !== event.currentTarget) return
      event.preventDefault()
      if (!busy) close()
    }}>
    <h3 id="group-editor-heading" tabIndex={-1}>{review ? '确认变更' : '批量管理'} · {kind === 'hunt' ? '狩猎' : '特殊 FATE'}</h3>
    {review ? <div className="group-review">
      {changes.map(({ target, previous_world_ids, world_ids }) => <div key={target.id}>
        <strong>{title(target)}</strong>
        <p>原订阅：{worldNames(worlds, previous_world_ids) || '未订阅'}</p>
        <div>保存后：{worldNames(worlds, world_ids) || '取消订阅'}</div>
      </div>)}
    </div> : <>
      <div className="group-settings">
        <div className="group-field">服务器
          <HuntWorlds variant="field" worlds={worlds} ids={ids} busy={false} onChange={setIds}/>
        </div>
      </div>
      {kind === 'fate' && <>
        <div className="group-filter">
          <Choice label="版本" value={version} onChange={value => {
            setVersion(value)
            try { localStorage.setItem(versionKey, value) } catch { /* Storage unavailable. */ }
          }} options={[{ value: '', label: '全部版本' }, ...versions.map(value => ({ value, label: value }))]}/>
          <input type="search" value={query} onChange={e => setQuery(e.target.value)}
            aria-label="搜索特殊 FATE" placeholder="昵称、全名或地区"/>
        </div>
      </>}
      <div className="group-select-all"><button disabled={!visible.length || !ids.length} onClick={() => toggle(visible, !all)}>
        {all ? '取消全选当前结果' : '全选当前结果'}</button>
        <span role="status">{ids.length ? `已选 ${ids.length} 服` : '无可用服务器'}</span>
      </div>
      <div className="group-targets" role="group" aria-label="选择目标">
        {visible.map(t => {
          const n = count(t)
          return <label key={t.id} className="group-target">
          <input type="checkbox" disabled={!ids.length} checked={n > 0 && n === ids.length}
            ref={node => { if (node) node.indeterminate = n > 0 && n < ids.length }}
            onChange={e => toggle([t], e.target.checked)}/>
          {kind === 'fate' && <span className="group-version">{t.stages[0]?.version ?? '—'}</span>}
          <span><strong>{t.label}</strong>
            {t.stages.length > 0 && <small>{[...new Set(t.stages.map(s => s.zone))].join('、')}</small>}
            {n > 0 && n < ids.length && <small>已选服务器中 {n} / {ids.length} 服订阅</small>}
          </span>
          {kind === 'fate' && <span className="group-stages">{[...new Map(t.stages.map(s => [s.name, s])).values()].map(s =>
            <span key={s.name}>{s.final ? '' : '前置 · '}{s.name}</span>)}</span>}
          </label>
        })}
        {!visible.length && <p>没有匹配的目标，请调整筛选。</p>}
      </div>
    </>}
    {oversized && <p role="alert">新增后每项最多 64 服。已有超限订阅仍可减少或移除。</p>}
    {error && <p role="alert">{error}</p>}
    <footer>
      <button className="group-action" disabled={busy} onClick={close}>取消</button>
      {review ? <>
        {!draft.remove && <button className="group-action" disabled={busy} onClick={() => { setError(''); setReview(false) }}>返回修改</button>}
        <button className="group-action primary-save" disabled={busy} onClick={submit}>{busy ? '保存中…' : '确认保存'}</button>
      </> : <button className="group-action primary-save" disabled={oversized || !changes.length || !ids.length}
        onClick={() => setReview(true)}>{changes.length ? `核对 ${changes.length} 项变更` : '暂无变更'}</button>}
    </footer>
  </dialog>
}

export function GroupSubscriptions({ group, directory, busy, save }: Props) {
  const [draft, setDraft] = useState<Draft>()
  const [notice, setNotice] = useState('')
  function open(scope: Scope, initial: Target[], remove = false) {
    setNotice('')
    setDraft({ scope, initial, remove })
  }
  return <>
    {notice && <p role="status">{notice}</p>}
    {scopes(group, directory).map(scope => {
      const rows = aggregate(scope.targets)
      const label = scope.kind === 'hunt' ? '狩猎' : '特殊 FATE'
      return <section className="group-section" key={label} aria-label={`${label}订阅`}>
        <div className="group-bar"><h3>{label}订阅</h3>
          <button className="group-action" disabled={busy || !scope.targets.length}
            onClick={() => open(scope, [])}>批量管理</button></div>
        {!rows.length && <p>这个群尚未开启{label}订阅。</p>}
        {rows.map(([key, items]) => <div className="group-sub" key={key}>
          <div className="group-summary"><strong>{items.map(title).join('、')}</strong>
            <p>{worldNames(scope.worlds, items[0].ids)}</p></div>
          <button className="group-action" disabled={busy} onClick={() => open(scope, items)}>修改</button>
          <button className="group-action" disabled={busy} onClick={() => open(scope, items, true)}>移除</button>
        </div>)}
      </section>
    })}
    {draft && <Editor draft={draft} busy={busy} close={() => setDraft(undefined)} save={async batch => {
      const result = await save(batch)
      if (!result) setNotice('群订阅已保存。')
      return result
    }}/>}
  </>
}
