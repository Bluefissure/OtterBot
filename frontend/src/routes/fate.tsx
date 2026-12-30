import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useMatch } from 'react-router'
import { ChevronLeft, ChevronRight, ListFilter, Search, X } from 'lucide-react'
import { LoginRequired } from '../components/login-required'
import { Choice } from '../components/ui/select'
import { ClockSwitch } from './ClockSwitch'
import { HuntWorlds } from './huntWorlds'
import { ClockActions, usePush } from './huntPush'
import { FateNotifications } from './fatePush'
import { useFateStream, useSnapshot, type Entry, type Snapshot, type View } from './fateData'
import { FateHead, FateRows } from './fateRows'
import './hunt.css'
import './fate.css'

export type FateFilters = { world_ids: number[]; target_ids?: number[]; version?: string; query?: string }
type Session = { active: boolean; requireLogin: () => void }
const views = { clock: '全部时钟', active: '进行中', history: '历史记录' }
const streamText = { connecting: '正在连接', live: '实时监听中', retrying: '正在重连', failed: '连接中断，定时刷新' }
const limit = 50

function stored(key: string) {
  try { return localStorage.getItem(key) } catch { return null }
}
function save(key: string, value: string) {
  try { localStorage.setItem(`fate-${key}`, value) } catch { /* Keep preferences for this session. */ }
}
function savedWorlds(key: 'hunt' | 'fate', names: Map<number, string>) {
  try {
    const value = JSON.parse(stored(`${key}-worlds`) ?? 'null')
    if (Array.isArray(value) && value.length && value.length <= 64 && value.every(id => names.has(id)))
      return [...new Set<number>(value)]
  } catch { /* Ignore invalid preferences. */ }
  if (key === 'hunt') {
    const legacy = Number(stored('hunt-world'))
    if (names.has(legacy)) return [legacy]
  }
}

function Targets({ entries, ids, choose }: { entries: Entry[]; ids?: number[]; choose: (ids?: number[]) => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [draft, setDraft] = useState<Set<number> | null>(null)
  const targets = useMemo(() => [...new Map(entries.map(entry => [entry.target_id, entry])).values()], [entries])
  const allIds = useMemo(() => targets.map(t => t.target_id), [targets])
  return <>
    <button className="fate-choose" aria-haspopup="dialog" aria-expanded={!!draft} onClick={() => {
      setDraft(new Set(ids ?? allIds))
      dialog.current?.showModal()
    }}><ListFilter size={17}/>{ids ? `已选 ${ids.length} 类` : '全部目标'}</button>
    <dialog ref={dialog} className="hunt-picker fate-picker" aria-label="选择特殊 FATE" onClose={() => setDraft(null)}>
      <header><strong>选择目标</strong>
        <button onClick={() => setDraft(new Set(allIds))}>全选</button><button onClick={() => setDraft(new Set())}>清空</button>
        <button aria-label="关闭" onClick={() => dialog.current?.close()}><X size={19}/></button>
      </header>
      <div className="hunt-areas">
        <p>每个目标包含全部阶段和变体，通知只提醒最终战。</p>
        <div className="hunt-world-grid">{draft && targets.map(t => <button key={t.target_id} aria-pressed={draft.has(t.target_id)}
          onClick={() => {
            const next = new Set(draft)
            if (next.has(t.target_id)) next.delete(t.target_id)
            else next.add(t.target_id)
            setDraft(next)
          }}><span>{t.version}</span><strong>{t.nickname}</strong></button>)}</div>
      </div>
      <footer><span role="status">{draft?.size ? `已选 ${draft.size} 类` : '至少选择 1 类'}</span>
        <button onClick={() => dialog.current?.close()}>取消</button>
        <button className="hunt-apply" disabled={!draft?.size} onClick={() => {
          if (!draft?.size) return
          choose(draft.size === targets.length ? undefined : [...draft])
          dialog.current?.close()
        }}>确认</button>
      </footer>
    </dialog>
  </>
}

export default function Fate() {
  const active = !!useMatch('/fate/')
  const [denied, setDenied] = useState(false)
  const [session, setSession] = useState(0)
  const requireLogin = useCallback(() => setDenied(true), [])
  useEffect(() => {
    function change(event: StorageEvent) {
      if (event.key !== 'otter-signed-in' && event.key !== 'otter-session-change') return
      setSession(value => value + 1)
      setDenied(event.newValue === '0')
    }
    window.addEventListener('storage', change)
    return () => window.removeEventListener('storage', change)
  }, [])
  useEffect(() => { if (active) setDenied(false) }, [active])
  if (denied) return active ? <LoginRequired returnTo="/fate/"/> : null
  return <FateSession key={session} active={active} requireLogin={requireLogin}/>
}

function FateSession({ active, requireLogin }: Session) {
  // Only the snapshot endpoint resolves the default world. Validate local selections before mounting alerts.
  const { snapshot, error, refresh } = useSnapshot('{"limit":1}', true, requireLogin, true)
  if (snapshot) return <Board active={active} requireLogin={requireLogin} initial={snapshot.data}/>
  return active ? <section className="wrap panel hunt fate" aria-label="特殊 FATE">
    {error ? <div className="hunt-error" role="alert">{error}<button onClick={refresh}>重试</button></div>
      : <div className="hunt-empty" role="status">正在读取特殊 FATE…</div>}
  </section> : null
}

function Board({ active, requireLogin, initial }: Session & { initial: Snapshot }) {
  const { worlds, catalog } = initial
  const names = useMemo(() => new Map(worlds.map(w => [w.id, w.name])), [worlds])
  const [chosen, setChosen] = useState(() => savedWorlds('fate', names))
  // This board also mounts behind Hunt. Seed only on the first actual visit.
  const worldIds = useMemo(() => {
    if (chosen || !active) return chosen ?? initial.world_ids
    return savedWorlds('fate', names) ?? savedWorlds('hunt', names) ?? initial.world_ids
  }, [active, chosen, names, initial.world_ids])
  useEffect(() => {
    if (!active || chosen) return
    save('worlds', JSON.stringify(worldIds))
    setChosen(worldIds)
  }, [active, chosen, worldIds])
  const [targets, setTargets] = useState<number[]>()
  const versions = useMemo(() => [
    { value: '', label: '全部版本' },
    ...[...new Set(catalog.map(t => t.version))].sort((a, b) => Number(b) - Number(a)).map(value => ({ value, label: value })),
  ], [catalog])
  const [version, setVersion] = useState(() => {
    const savedVersion = stored('fate-version')
    return versions.find(v => v.value === savedVersion)?.value ?? ''
  })
  const [query, setQuery] = useState('')
  const [term, setTerm] = useState('')
  const [view, setView] = useState<View>('clock')
  const [beforeHistory, setBeforeHistory] = useState<{ chosen?: number[]; filters: FateFilters }>()
  const [descending, setDescending] = useState(false)
  const [page, setPage] = useState(0)
  const [visible, setVisible] = useState(!document.hidden)
  const search = useRef<HTMLInputElement>(null)
  const results = useRef<HTMLDivElement>(null)
  useEffect(() => {
    function changed() { setVisible(!document.hidden) }
    document.addEventListener('visibilitychange', changed)
    return () => document.removeEventListener('visibilitychange', changed)
  }, [])
  useEffect(() => {
    if (!active) return
    function shortcut(event: KeyboardEvent) {
      if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey || event.isComposing ||
          (event.target instanceof HTMLElement && event.target.closest('input, textarea, select, dialog, [contenteditable], [role=combobox], [role=listbox]'))) return
      event.preventDefault()
      search.current?.focus()
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [active])
  useEffect(() => {
    const value = query.trim()
    if (value === term) return
    const timer = window.setTimeout(() => { setTerm(value); setPage(0) }, value ? 250 : 0)
    return () => window.clearTimeout(timer)
  }, [query, term])
  const filters = useMemo<FateFilters>(() => ({
    world_ids: worldIds, target_ids: targets, version: version || undefined, query: term || undefined,
  }), [worldIds, targets, version, term])
  const body = JSON.stringify({ ...filters, view, sort: descending ? 'desc' : 'asc', offset: page * limit, limit })
  const watching = active && visible
  const { snapshot, error, refresh, busy, update } = useSnapshot(body, watching, requireLogin)
  const push = usePush('fate_filters', beforeHistory?.filters ?? filters, active && !!chosen && view !== 'history', requireLogin, refresh)
  const { state } = useFateStream(worldIds.join(','), push.device?.login, watching && view !== 'history', update, push.retry)
  const connected = state === 'live'
  useEffect(() => {
    if (!watching || connected || view === 'history') return
    const timer = window.setInterval(refresh, 30000)
    return () => window.clearInterval(timer)
  }, [watching, connected, refresh, view])
  const total = snapshot?.data.total
  useEffect(() => {
    if (total !== undefined && page && page * limit >= total) setPage(Math.max(0, Math.ceil(total / limit) - 1))
  }, [page, total])
  function chooseWorlds(ids: number[]) {
    const same = ids.length === worldIds.length && ids.every(id => worldIds.includes(id))
    setChosen(same ? worldIds : ids)
    if (view !== 'history') save('worlds', JSON.stringify(ids))
    if (!same) setPage(0)
  }
  function chooseVersion(value: string) {
    if (view !== 'history') save('version', value)
    setVersion(value)
    setPage(0)
  }
  function clear() {
    setQuery('')
    setTerm('')
    setTargets(undefined)
    chooseVersion('')
  }
  function go(next: number) {
    setPage(next)
    results.current?.focus({ preventScroll: true })
    results.current?.scrollIntoView({ block: 'start' })
  }
  return <section className="wrap panel hunt fate" hidden={!active} aria-label="特殊 FATE">
    {active && <div className="hunt-controls">
      <ClockSwitch/>
      <HuntWorlds worlds={worlds} ids={worldIds} busy={busy} onChange={chooseWorlds}/>
      <Targets entries={catalog} ids={targets} choose={ids => { setTargets(ids); setPage(0) }}/>
      <ClockActions push={push} busy={busy} refresh={refresh}>
        <span role="status" data-stream={error ? 'failed' : state}>{error ? '刷新失败' : view === 'history' ? '历史筛选不影响通知' : streamText[state]}</span>
      </ClockActions>
    </div>}
    <FateNotifications push={push} active={active}
      worlds={worlds} catalog={catalog}/>
    {active && <>
      <div className="hunt-filters">
        <div className="hunt-tabs">{(Object.keys(views) as View[]).map(key =>
          <button key={key} aria-pressed={view === key} onClick={() => {
            if (key === view) return
            if (key === 'history') setBeforeHistory({ chosen, filters })
            else if (beforeHistory) {
              const saved = beforeHistory.filters
              setChosen(beforeHistory.chosen); setTargets(saved.target_ids); setVersion(saved.version ?? '')
              setQuery(saved.query ?? ''); setTerm(saved.query ?? '')
              setBeforeHistory(undefined)
            }
            setView(key); setDescending(key === 'history'); setPage(0)
          }}>{views[key]}</button>)}</div>
        <div className="hunt-find">
          <label className="hunt-search"><Search size={18}/>
            <input ref={search} aria-label="搜索昵称、全名或地区" placeholder="昵称、全名或地区" maxLength={256}
              value={query} onChange={event => setQuery(event.target.value)}/>
            {query ? <button aria-label="清空搜索" onClick={() => { setQuery(''); search.current?.focus() }}><X size={16}/></button> : <kbd>/</kbd>}
          </label>
          <Choice label="版本" value={version} onChange={chooseVersion} options={versions}/>
        </div>
      </div>
      {error && <div className="hunt-error" role="alert">{error}{snapshot && '当前显示上次读取的记录。'}<button onClick={refresh}>重试</button></div>}
      <div ref={results} tabIndex={-1} aria-label={views[view]} role="region" className="fate-results">
        <FateHead view={view} descending={descending} toggle={() => { setDescending(!descending); setPage(0) }}/>
        {snapshot ? <FateRows key={body} data={snapshot.data} offset={snapshot.offset} view={view} names={names}
          clear={term || targets || version ? clear : undefined}/>
          : !error && <div role="status" className="hunt-empty">正在读取{views[view]}…</div>}
      </div>
      {total !== undefined && total > limit && <nav className="fate-pages" aria-label="记录分页">
        <button disabled={!page} onClick={() => go(page - 1)}><ChevronLeft size={17}/>上一页</button>
        <span>{page + 1} / {Math.ceil(total / limit)} · 共 {total} 条</span>
        <button disabled={(page + 1) * limit >= total} onClick={() => go(page + 1)}>下一页<ChevronRight size={17}/></button>
      </nav>}
      <div className="hunt-note"><span>本地时间 · 展开查看触发说明和目击详情</span>
        <span>{view === 'clock' ? '刷新窗口仅供参考，不保证出现。' : '目击时间不代表开始或结束，超时未确认的场次标为状态未知。'}</span>
      </div>
    </>}
  </section>
}
