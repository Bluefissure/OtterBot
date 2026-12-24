import { memo, useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, ChevronDown, RefreshCw, Search, Star, Telescope, X } from 'lucide-react'
import { LoginRequired } from '../components/login-required'
import { Choice } from '../components/ui/select'
import './hunt.css'

const sources = { bird: '银山雀', sonar: 'Sonar', manual: '手动上报' }
const sourceOptions = [
  { value: '', label: '全部来源' },
  ...Object.entries(sources).map(([value, label]) => ({ value, label })),
]
const areas: Record<number, string> = { 1: '陆行鸟', 6: '莫古力', 7: '猫小胖', 8: '豆豆柴' }
const stages = ['全部', '触发期', '冷却中'] as const
type Source = keyof typeof sources
type Report = { killed: number; base: number; spawn: number; pop: number }
type Target = {
  name: string; zone: string; instance: number | null; version: string | null
  rank: string; info: string; reports: Partial<Record<Source, Report>>
}
type Snapshot = {
  now: number; now_ms: number; next_expiry: number | null
  world_id: number; maintenance: number | null; targets: Target[]
  worlds: { id: number; name: string; area: number }[]
  versions: string[]; counts: [number, number, number]; total: number; next_transition: number | null
}

function stored(key: string) {
  try { return localStorage.getItem(`hunt-${key}`) } catch { return null }
}
function save(key: string, value: string) {
  try { localStorage.setItem(`hunt-${key}`, value) } catch { /* Keep session preferences in React. */ }
}
function savedWorld() {
  const value = stored('world') ?? ''
  return /^[1-9]\d*$/.test(value) && Number.isSafeInteger(Number(value)) ? Number(value) : 0
}
function savedVersion(world: number) {
  const value = stored(`version-${world}`) ?? ''
  return /^[2-7]\.0$/.test(value) ? value : ''
}
function savedStars(): Set<string> {
  try {
    const stars = JSON.parse(stored('stars') ?? '[]')
    if (Array.isArray(stars)) return new Set(stars.filter(s =>
      typeof s === 'string' && s.length <= 128 && /^[1-9]\d*:.+:.+:(?:null|\d+)$/.test(s)))
  } catch { /* Ignore unreadable preferences. */ }
  return new Set()
}

function useSnapshot(world: number, current: number, body: string, term: string, resolveWorld: (id: number) => void,
  requireLogin: () => void) {
  const [snapshot, setSnapshot] = useState<{ body: string; data: Snapshot; offset: number }>()
  const lastTerm = useRef('')
  const onResolveWorld = useEffectEvent(resolveWorld)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [visible, setVisible] = useState(!document.hidden)
  const [connected, setConnected] = useState(false)
  const request = useRef<(() => void) | null>(null)
  function refresh() { request.current?.() }

  useEffect(() => {
    const change = () => setVisible(!document.hidden)
    document.addEventListener('visibilitychange', change)
    return () => document.removeEventListener('visibilitychange', change)
  }, [])

  useEffect(() => {
    if (!visible) return
    let stopped = false
    let loading = false
    let pending = false
    let timer: number
    let controller: AbortController
    setBusy(true)
    setError('')
    async function load() {
      if (stopped || document.hidden) return
      loading = true
      lastTerm.current = term
      setBusy(true)
      controller = new AbortController()
      const deadline = window.setTimeout(() => controller.abort(), 12000)
      let delay: number | undefined = 30000 // Retry failed snapshots even on a healthy stream.
      try {
        const response = await fetch('/api/hunt', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body,
          signal: controller.signal, cache: 'no-store', credentials: 'same-origin',
        })
        if (stopped) return
        if (response.status === 401) {
          stopped = true
          requireLogin()
          return
        }
        if (!response.ok) {
          if (response.status === 404 && world) onResolveWorld(0)
          else setError('狩猎记录暂时不可用。')
          return
        }
        const data: Snapshot = await response.json()
        if (stopped) return
        if (!world) onResolveWorld(data.world_id)
        setSnapshot({ body, data, offset: data.now_ms - performance.now() })
        setError('')
        const boundary = Math.min(data.next_transition ?? Infinity, data.next_expiry ?? Infinity)
        delay = Number.isFinite(boundary) ? Math.max(1, boundary * 1000 - data.now_ms) : undefined
      } catch {
        if (!stopped) setError(controller.signal.aborted ? '狩猎时钟请求超时，请稍后重试。' : '无法连接狩猎时钟，请检查网络后重试。')
      } finally {
        window.clearTimeout(deadline)
        loading = false
        if (!stopped) {
          setBusy(false)
          if (pending) delay = 0
          pending = false
          if (delay !== undefined) timer = window.setTimeout(load, delay)
        }
      }
    }
    // Never overlap requests. A ready/update received in flight needs one newer snapshot.
    request.current = () => {
      if (loading) pending = true
      else {
        window.clearTimeout(timer)
        timer = window.setTimeout(load, 0)
      }
    }
    timer = window.setTimeout(load, term && term !== lastTerm.current ? 250 : 0)
    return () => {
      stopped = true
      request.current = null
      window.clearTimeout(timer)
      controller?.abort()
    }
  }, [world, body, term, visible, requireLogin])

  useEffect(() => {
    setConnected(false)
    if (!visible || !current) return
    let stream: EventSource | undefined
    let retry: number
    let update: number | undefined
    let failures = 0
    function connect() {
      if (document.hidden || !window.EventSource) return
      const events = new EventSource(`/api/hunt/events?world_id=${current}`)
      stream = events
      events.addEventListener('ready', () => {
        failures = 0
        setConnected(true)
        refresh()
      })
      events.addEventListener('update', () => {
        if (update === undefined) update = window.setTimeout(() => {
          update = undefined
          refresh()
        }, 150)
      })
      events.addEventListener('unauthorized', () => {
        events.close()
        requireLogin()
      })
      events.onerror = () => {
        events.close()
        setConnected(false)
        if (!failures) refresh() // EventSource hides HTTP 401.
        retry = window.setTimeout(connect, Math.min(60000, 2000 * 2 ** failures++))
      }
    }
    connect()
    return () => {
      stream?.close()
      window.clearTimeout(retry)
      window.clearTimeout(update)
    }
  }, [current, visible, requireLogin])
  useEffect(() => {
    if (!visible || !current || connected) return
    const fallback = window.setInterval(refresh, 60000)
    return () => window.clearInterval(fallback)
  }, [visible, current, connected])

  const match = snapshot?.body === body ? snapshot : undefined
  const catalog = !world || snapshot?.data.world_id === world ? snapshot?.data : undefined
  return {
    data: match?.data, offset: match?.offset, visible, connected,
    catalog, worlds: snapshot?.data.worlds ?? [], error, busy, refresh,
  }
}

const calendar = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit' })
const clock = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hourCycle: 'h23', hour: '2-digit', minute: '2-digit' })
const precise = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hourCycle: 'h23', hour: '2-digit', minute: '2-digit', second: '2-digit' })
const Timestamp = memo(function Timestamp({ time }: { time: number }) {
  return <time dateTime={new Date(time * 1000).toISOString()} title={precise.format(time * 1000)}>
    <span>{calendar.format(time * 1000)}</span> {clock.format(time * 1000)}
  </time>
})
function duration(minutes: number) {
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`
}

export default function Hunt() {
  const [loginRequired, setLoginRequired] = useState(false)
  if (loginRequired) return <LoginRequired returnTo="/hunt/" />
  return <Clock requireLogin={() => setLoginRequired(true)}/>
}

function Clock({ requireLogin }: { requireLogin: () => void }) {
  const [world, setWorld] = useState(savedWorld)
  const [source, setSource] = useState<Source | ''>('')
  const versions = useRef(new Map<number, string>())
  const [version, setVersion] = useState(() => world ? savedVersion(world) : '')
  const [stage, setStage] = useState<typeof stages[number]>('全部')
  const [query, setQuery] = useState('')
  const [onlyStars, setOnlyStars] = useState(false)
  const [stars, setStars] = useState(savedStars)
  const [expanded, setExpanded] = useState('')
  const [descending, setDescending] = useState(true)
  const search = useRef<HTMLInputElement>(null)
  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey || event.isComposing ||
          (event.target instanceof HTMLElement && event.target.closest('input, textarea, select, [contenteditable], [role=combobox], [role=listbox]'))) return
      event.preventDefault()
      search.current?.focus()
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])
  const [defaultWorld, setDefaultWorld] = useState(0)
  const current = world || defaultWorld
  function chooseWorld(id: number) {
    setWorld(id)
    setDefaultWorld(0)
    save('world', String(id))
    setExpanded('')
    setVersion(id ? versions.current.get(id) ?? savedVersion(id) : '')
  }
  function resolveWorld(id: number) {
    if (!id) return chooseWorld(0)
    if (id !== defaultWorld) {
      setDefaultWorld(id)
      save('world', String(id))
      setVersion(versions.current.get(id) ?? savedVersion(id))
    }
  }
  const term = query.trim()
  const favorites = onlyStars ? stars : null
  const body = useMemo(() => JSON.stringify({
    world_id: world || undefined, version: version || undefined, source: source || undefined,
    stage: stage === '全部' ? undefined : stage === '触发期' ? 'active' : 'cooling',
    query: term || undefined,
    favorites: favorites ? [...favorites].filter(key => key.startsWith(`${current}:`)).slice(0, 2048) : undefined,
  }), [world, current, version, source, stage, term, favorites])
  const { data, catalog, worlds, error, busy, refresh, offset, visible, connected } = useSnapshot(world, current, body, term, resolveWorld, requireLogin)
  function chooseVersion(value: string) {
    if (!current) return
    versions.current.set(current, value)
    save(`version-${current}`, value)
    setVersion(value)
  }
  function toggleStar(key: string) {
    const next = new Set(stars)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    save('stars', JSON.stringify([...next]))
    setStars(next)
  }
  function clearFilters() {
    setSource(''); setOnlyStars(false); setQuery(''); chooseVersion(''); setStage('全部')
  }
  const targets = useMemo(() => {
    const rows: HuntTarget[] = []
    if (!data) return rows
    for (const target of data.targets) {
      const history = (Object.entries(target.reports) as [Source, Report][]).sort((a, b) => b[1].killed - a[1].killed)
      const latest = source ? history.find(([s]) => s === source) : history[0]
      if (!latest) continue
      const id = `${data.world_id}:${target.zone}:${target.name}:${target.instance}`
      rows.push({ target, id, history, origin: latest[0], report: latest[1] })
    }
    return rows
  }, [data, source])
  const worldOptions = useMemo(() => worlds.map(w => ({
    value: String(w.id), label: areas[w.area] ? `${areas[w.area]} / ${w.name}` : w.name,
  })), [worlds])
  const versionOptions = useMemo(() => {
    const available = new Set(catalog?.versions)
    if (version) available.add(version)
    return [
      { value: '', label: '全部版本' },
      ...[...available].sort().reverse().map(value => ({ value, label: value })),
    ]
  }, [catalog, version])
  const counts = data?.counts ?? [0, 0, 0]

  return <section className="wrap panel hunt" aria-label="狩猎时钟">
    <div className="hunt-controls">
      <Choice label="服务器" className="hunt-world" disabled={!worlds.length}
        value={worlds.length ? String(current) : ''} onChange={value => chooseWorld(Number(value))}
        options={worlds.length ? worldOptions : [{ value: '', label: busy ? '读取服务器…' : '服务器不可用' }]} />
      <Choice label="数据来源" value={source} onChange={value => setSource(value as Source | '')} options={sourceOptions} />
      {data?.maintenance != null && <span className="hunt-maintenance">最近维护 <Timestamp time={data.maintenance}/></span>}
      <div className="hunt-sync">
        {data && <span className={error ? 'hunt-stale' : ''}>{precise.format(data.now * 1000)} {error ? '旧记录' : '更新'}</span>}
        <button type="button" disabled={busy} onClick={refresh} title="立即刷新" aria-label="立即刷新">
          <RefreshCw size={15}/>{busy ? '刷新中…' : connected ? '立即刷新' : '定时同步'}
        </button>
      </div>
    </div>
    {error && <div role="alert" className="hunt-error">{error}
      <button onClick={refresh}>重试</button>{!!world && <button onClick={() => chooseWorld(0)}>恢复默认服</button>}
      <a href="https://xn--v9x.net/hunt/sonar/">访问旧站时钟</a>
    </div>}
    <div className="hunt-filters">
      <div className="hunt-tabs">{stages.map((name, i) => <button key={name} aria-pressed={stage === name} onClick={() => setStage(name)}>
        {name} <span>{counts[i]}</span>
      </button>)}
        <button className="hunt-only" aria-pressed={onlyStars} onClick={() => setOnlyStars(!onlyStars)}>
          <Star size={18} fill={onlyStars ? 'currentColor' : 'none'}/>只看收藏
        </button>
      </div>
      <div className="hunt-find">
        <label className="hunt-search"><Search size={18}/>
          <input ref={search} aria-label="搜索狩猎怪或地区" placeholder="搜索狩猎怪或地区" maxLength={256} value={query} onChange={e => setQuery(e.target.value)}/>
          {query ? <button aria-label="清空搜索" onClick={() => { setQuery(''); search.current?.focus() }}><X size={16}/></button> : <kbd>/</kbd>}
        </label>
        <Choice label="版本" value={version} onChange={chooseVersion} options={versionOptions} />
      </div>
    </div>
    <div className="hunt-head hunt-columns">
      <span>狩猎怪 / 地区</span><span>版本</span>
      <button onClick={() => setDescending(!descending)} aria-label={`刷新进度，当前${descending ? '降序' : '升序'}`}>
        刷新进度 {descending ? <ArrowDown size={16}/> : <ArrowUp size={16}/>}
      </button><span>触发开始</span><span>必定触发</span>
    </div>
    {!targets.length && (data || !error) && <div className="hunt-empty" role="status"><Telescope size={34}/>
      {!data ? '正在读取狩猎记录…' : !data.total && !version && !term && !source && !onlyStars && stage === '全部' ? '该服近 7 天没有可计算的狩猎记录，请切换服务器或稍后刷新。'
        : <>{onlyStars && !stars.size ? '点击狩猎怪旁的星标，在此设备收藏分线。' : '没有符合条件的狩猎怪。'}<button onClick={clearFilters}>清除筛选</button></>}
    </div>}
    {!!targets.length && offset !== undefined && <Rows targets={targets} offset={offset} visible={visible}
      descending={descending} expanded={expanded} setExpanded={setExpanded} stars={stars} toggleStar={toggleStar}/>}
    <div className="hunt-note">北京时间 · 倒计时为小时:分钟 · 触发期不代表已出现<span>近 7 天狩猎记录 · 同分线取所选来源最新上报</span></div>
  </section>
}

type HuntTarget = {
  target: Target; id: string; history: [Source, Report][]; origin: Source; report: Report
}
type Actions = { setExpanded: (id: string) => void; toggleStar: (id: string) => void }

function Rows({ targets, offset, visible, descending, expanded, setExpanded, stars, toggleStar }: Actions & {
  targets: HuntTarget[]; offset: number; visible: boolean; descending: boolean; expanded: string; stars: Set<string>
}) {
  const [, tick] = useState(0)
  useEffect(() => {
    if (!visible) return
    const interval = window.setInterval(() => tick(n => n + 1), 1000)
    return () => window.clearInterval(interval)
  }, [visible])
  const now = Math.floor((performance.now() + offset) / 1000)
  const rows = targets.map(row => {
    const { base, spawn, pop } = row.report
    const cooling = now < spawn
    const progress = cooling ? (now - base) / (spawn - base) : (now - spawn) / (pop - spawn)
    return { row, cooling, progress }
  })
  rows.sort((a, b) => (descending ? 1 : -1) * (Number(a.cooling) - Number(b.cooling) ||
    b.progress - a.progress || a.row.report.pop - b.row.report.pop))
  return rows.map(({ row, cooling, progress }) =>
    <Row key={row.id} row={row} open={expanded === row.id} starred={stars.has(row.id)}
      toggleStar={toggleStar} setExpanded={setExpanded} cooling={cooling}
      minutes={Math.max(0, Math.ceil(((cooling ? row.report.spawn : row.report.pop) - now) / 60))}
      percent={Math.round(Math.max(0, Math.min(progress, 1)) * 1000) / 10}/>)
}

const Row = memo(function Row({ row, open, starred, toggleStar, setExpanded, cooling, minutes, percent }: Actions & {
  row: HuntTarget; open: boolean; starred: boolean; cooling: boolean; minutes: number; percent: number
}) {
  const { target, id: key, history, origin, report } = row
  const { name, instance, rank, zone, info } = target
  const { spawn, pop, base, killed } = report
  const line = instance === null ? '分线未知' : `${instance} 线`
  return <article className="hunt-item">
    <button className="hunt-star" aria-pressed={starred} aria-label={`${starred ? '取消收藏' : '收藏'}${name} ${line}`} onClick={() => toggleStar(key)}>
      <Star size={21} fill={starred ? 'currentColor' : 'none'}/>
    </button>
    <button className="hunt-row hunt-columns" aria-expanded={open} onClick={() => setExpanded(open ? '' : key)}>
      <span className="hunt-name"><b>{rank}</b><span><strong>{name}</strong><small>{zone} · {line}</small></span></span>
      <span className="hunt-version" data-version={target.version}>{target.version ?? '—'}</span>
      <span className={`hunt-progress${cooling ? ' is-cooling' : ''}`}>
        <span><b>{cooling ? '冷却中' : '触发期'}</b>{!minutes ? '已达必定时间' : `${cooling ? '距开始' : '距必定'} ${duration(minutes)}`}</span>
        <span className="hunt-track"><i style={{ width: `${percent}%` }}/></span>
      </span>
      <span className="hunt-time"><span>开始 </span><Timestamp time={spawn}/></span>
      <span className="hunt-time"><span>必定 </span><Timestamp time={pop}/></span>
      <ChevronDown size={18}/>
    </button>
    {open && <div className="hunt-detail">
      <div><b>触发条件</b>{info || '暂无公开条件'}</div>
      <div><b>计时依据</b>{base > killed ? '维护后首次刷新' : `${sources[origin]} 击杀记录`} · <Timestamp time={base}/></div>
      <div><b>最近上报</b>{history.map(([id, event]) => <span key={id} className={origin === id ? 'hunt-current' : ''}>{sources[id]} <Timestamp time={event.killed}/></span>)}</div>
    </div>}
  </article>
})
