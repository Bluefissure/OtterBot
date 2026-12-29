import { memo, useCallback, useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import { useMatch } from 'react-router'
import { ArrowDown, ArrowUp, Bell, BellRing, ChevronDown, RefreshCw, Search, Star, Telescope, X } from 'lucide-react'
import { useHuntNotifications, type HuntAlerts } from './huntNotifications'
import { HuntPush } from './huntPush'
import { HuntWorlds, type World } from './huntWorlds'
import { LoginRequired } from '../components/login-required'
import { Choice } from '../components/ui/select'
import './hunt.css'

const sources = { bird: '银山雀', sonar: 'Sonar', manual: '手动上报' }
const sourceOptions = [
  { value: '', label: '全部来源' },
  ...Object.entries(sources).map(([value, label]) => ({ value, label })),
]
const stages = ['全部', '触发期', '冷却中'] as const
type Source = keyof typeof sources
type Report = { killed: number; base: number; spawn: number; pop: number }
type Target = {
  world_id: number; name: string; zone: string; instance: number | null; version: string | null
  rank: string; info: string; reports: Partial<Record<Source, Report>>
}
type Snapshot = {
  now: number; now_ms: number; next_expiry: number | null; can_test_notifications: boolean
  world_ids: number[]; maintenance: number | null; targets: Target[]
  worlds: World[]
  versions: string[]; counts: [number, number, number]; total: number; next_transition: number | null
}

function stored(key: string) {
  try { return localStorage.getItem(`hunt-${key}`) } catch { return null }
}
function save(key: string, value: string) {
  try { localStorage.setItem(`hunt-${key}`, value) } catch { /* Keep session preferences in React. */ }
}
function savedWorlds(): number[] {
  try {
    const ids = JSON.parse(stored('worlds') ?? 'null')
    if (Array.isArray(ids) && ids.length <= 64 && ids.every(id => Number.isSafeInteger(id) && id > 0))
      return [...new Set<number>(ids)]
  } catch { /* Fall back to the previous single-world preference. */ }
  const value = stored('world') ?? ''
  return /^[1-9]\d*$/.test(value) && Number.isSafeInteger(Number(value)) ? [Number(value)] : []
}
function versionKey(ids: number[]) {
  return [...ids].sort((a, b) => a - b).join(',')
}
function savedVersion(key: string) {
  const value = stored(`version-${key}`) ?? ''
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

function targetKey(target: Target) {
  return `${target.world_id}:${target.zone}:${target.name}:${target.instance}`
}

function useSnapshot(current: string, body: string, term: string, resolveWorlds: (ids: number[]) => void,
  requireLogin: () => void, alerts: HuntAlerts,
  source: Source | '', activeOnly: boolean, active: boolean) {
  const notify = useEffectEvent(alerts.notify)
  const updates = useRef(0)
  const generation = useRef(0)
  const [snapshot, setSnapshot] = useState<{ body: string; data: Snapshot; offset: number }>()
  const lastTerm = useRef('')
  const onResolveWorlds = useEffectEvent(resolveWorlds)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [visible, setVisible] = useState(!document.hidden)
  const watching = (active && visible) || alerts.enabled
  const [streamState, setStreamState] = useState<'connecting' | 'live' | 'retrying' | 'failed'>('connecting')
  const connected = streamState === 'live'
  const request = useRef<(() => void) | null>(null)
  function refresh() { request.current?.() }

  useEffect(() => {
    const change = () => setVisible(!document.hidden)
    document.addEventListener('visibilitychange', change)
    return () => document.removeEventListener('visibilitychange', change)
  }, [])

  useEffect(() => {
    updates.current = 0
    if (!watching) return
    let previous: Snapshot | undefined
    let baseline = -1
    let stopped = false
    let loading = false
    let pending = false
    let timer: number
    let controller: AbortController
    setBusy(true)
    setError('')
    async function load() {
      if (stopped) return
      loading = true
      const revision = updates.current
      const session = generation.current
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
          if (response.status === 404 && current) onResolveWorlds([])
          else setError('狩猎记录暂时不可用。')
          return
        }
        const data: Snapshot = await response.json()
        if (stopped) return
        if (revision && alerts.enabled && previous && baseline === session && generation.current === session) {
          let nowMs = data.now_ms
          const old = new Map(previous.targets.map(t => [targetKey(t), t]))
          let changes = data.targets
          // A kill moves a tracked row out of the active-only result.
          if (activeOnly && old.size) {
            const missing = new Set(old.keys())
            for (const t of changes) missing.delete(targetKey(t))
            if (missing.size) {
              const check = await fetch('/api/hunt', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ world_ids: data.world_ids, source: source || undefined,
                  favorites: missing.size <= 2048 ? [...missing] : undefined, stage: 'cooling' }),
                signal: controller.signal, cache: 'no-store',
              })
              if (stopped) return
              if (check.status === 401) { stopped = true; requireLogin(); return }
              if (check.ok) {
                const cooling: Snapshot = await check.json()
                nowMs = cooling.now_ms
                changes = changes.concat(cooling.targets)
              }
              if (stopped || generation.current !== session) return
            }
          }
          const latest = (item: Target) => source ? item.reports[source]?.killed ?? 0 :
            Math.max(...Object.values(item.reports).map(r => r.killed))
          for (const t of changes) {
            const key = targetKey(t)
            const before = old.get(key)
            if (!before) continue
            const killed = latest(t)
            if (killed <= latest(before) || nowMs - killed * 1000 > 60000) continue
            const line = t.instance === null ? '' : ` · ${t.instance} 线`
            const server = data.worlds.find(w => w.id === t.world_id)?.name
            void notify(key, killed, `${server ?? t.world_id} · ${t.name} 已触发`, {
              body: `${t.zone}${line} · ${clock.format(killed * 1000)}`, tag: `hunt:${key}`,
            })
          }
        }
        if (generation.current !== session) return
        baseline = session
        if (revision === updates.current) updates.current = 0
        previous = data
        if (!current) onResolveWorlds(data.world_ids)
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
  }, [current, body, term, watching, requireLogin, alerts.enabled, source, activeOnly])

  useEffect(() => {
    setStreamState('connecting')
    if (!watching || !current) return
    if (!window.EventSource) {
      setStreamState('failed')
      return
    }
    let stream: EventSource | undefined
    let retry: number
    let update: number | undefined
    let failures = 0
    function connect() {
      const events = new EventSource(`/api/hunt/events?world_id=${current}`)
      stream = events
      events.addEventListener('ready', () => {
        generation.current++
        updates.current = 0
        failures = 0
        setStreamState('live')
        refresh()
      })
      events.addEventListener('update', () => {
        updates.current++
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
        generation.current++
        updates.current = 0
        events.close()
        setStreamState(++failures >= 3 ? 'failed' : 'retrying')
        if (failures === 1) refresh() // EventSource hides HTTP 401.
        retry = window.setTimeout(connect, Math.min(60000, 2000 * 2 ** (failures - 1)))
      }
    }
    connect()
    return () => {
      stream?.close()
      window.clearTimeout(retry)
      window.clearTimeout(update)
    }
  }, [current, watching, requireLogin])
  useEffect(() => {
    if (!watching || !current || connected) return
    const fallback = window.setInterval(refresh, 60000)
    return () => window.clearInterval(fallback)
  }, [watching, current, connected])

  const match = snapshot?.body === body ? snapshot : undefined
  const catalog = snapshot?.data.world_ids.join(',') === current ? snapshot.data : undefined
  return {
    data: match?.data, offset: match?.offset, visible, streamState: error ? 'failed' : streamState,
    catalog, worlds: snapshot?.data.worlds ?? [], error, busy, refresh,
  }
}

const calendar = new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit' })
const clock = new Intl.DateTimeFormat('zh-CN', { hourCycle: 'h23', hour: '2-digit', minute: '2-digit' })
const precise = new Intl.DateTimeFormat('zh-CN', { hourCycle: 'h23', hour: '2-digit', minute: '2-digit', second: '2-digit', timeZoneName: 'short' })
const Timestamp = memo(function Timestamp({ time }: { time: number }) {
  return <time dateTime={new Date(time * 1000).toISOString()} title={precise.format(time * 1000)}>
    <span>{calendar.format(time * 1000)}</span> {clock.format(time * 1000)}
  </time>
})
function duration(minutes: number) {
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`
}

export default function Hunt() {
  const active = !!useMatch('/hunt/')
  const [session, setSession] = useState<'idle' | 'watching' | 'denied'>('idle')
  const requireLogin = useCallback(() => setSession('denied'), [])
  useEffect(() => {
    if (active && session === 'idle') setSession('watching')
    if (!active && session === 'denied') setSession('idle')
  }, [active, session])
  if (session === 'denied') return active ? <LoginRequired returnTo="/hunt/" /> : null
  if (!active && session === 'idle') return null
  return <Clock active={active} requireLogin={requireLogin}/>
}

function Clock({ active, requireLogin }: { active: boolean; requireLogin: () => void }) {
  const [worldIds, setWorldIds] = useState(savedWorlds)
  const current = worldIds.join(',')
  const [source, setSource] = useState<Source | ''>('')
  const versions = useRef(new Map<string, string>())
  const [version, setVersion] = useState(() => current ? savedVersion(versionKey(worldIds)) : '')
  const [stage, setStage] = useState<typeof stages[number]>('全部')
  const [query, setQuery] = useState('')
  const [onlyStars, setOnlyStars] = useState(false)
  const [stars, setStars] = useState(savedStars)
  const [expanded, setExpanded] = useState('')
  const [descending, setDescending] = useState(true)
  const search = useRef<HTMLInputElement>(null)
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
  function chooseWorlds(ids: number[]) {
    const key = versionKey(ids)
    if (key === versionKey(worldIds)) return
    setWorldIds(ids)
    save('worlds', JSON.stringify(ids))
    setExpanded('')
    setVersion(key ? versions.current.get(key) ?? savedVersion(key) : '')
  }
  const term = query.trim()
  const favorites = onlyStars ? stars : null
  const body = useMemo(() => {
    let keys: string[] | undefined
    if (favorites) {
      const selected = new Set(worldIds)
      keys = [...favorites].filter(key => selected.has(parseInt(key, 10))).slice(0, 2048)
    }
    return JSON.stringify({
      world_ids: worldIds.length ? worldIds : undefined, version: version || undefined, source: source || undefined,
      stage: stage === '全部' ? undefined : stage === '触发期' ? 'active' : 'cooling',
      query: term || undefined,
      favorites: keys,
    })
  }, [worldIds, version, source, stage, term, favorites])
  const alerts = useHuntNotifications()
  const { data, catalog, worlds, error, busy, refresh, offset, visible, streamState } =
    useSnapshot(current, body, term, chooseWorlds, requireLogin, alerts, source, stage === '触发期', active)
  function chooseVersion(value: string) {
    if (!current) return
    const key = versionKey(worldIds)
    versions.current.set(key, value)
    save(`version-${key}`, value)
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
    if (!active || !data) return rows
    const names = new Map(data.worlds.map(w => [w.id, w.name]))
    for (const target of data.targets) {
      const history = (Object.entries(target.reports) as [Source, Report][]).sort((a, b) => b[1].killed - a[1].killed)
      const latest = source ? history.find(([s]) => s === source) : history[0]
      if (!latest) continue
      const server = data.world_ids.length > 1 ? names.get(target.world_id) ?? String(target.world_id) : ''
      rows.push({ target, id: targetKey(target), server, history, origin: latest[0], report: latest[1] })
    }
    return rows
  }, [active, data, source])
  const versionOptions = useMemo(() => {
    const available = new Set(catalog?.versions)
    if (version) available.add(version)
    return [
      { value: '', label: '全部版本' },
      ...[...available].sort().reverse().map(value => ({ value, label: value })),
    ]
  }, [catalog, version])
  if (!active) return null
  const counts = data?.counts ?? [0, 0, 0]

  return <section className="wrap panel hunt" aria-label="狩猎时钟">
    <div className="hunt-controls">
      <HuntWorlds worlds={worlds} ids={worldIds} busy={busy} onChange={chooseWorlds}/>
      <Choice label="数据来源" value={source} onChange={value => setSource(value as Source | '')} options={sourceOptions} />
      {data?.maintenance != null && <span className="hunt-maintenance">最近维护 <Timestamp time={data.maintenance}/></span>}
      <div className="hunt-sync">
        <span role="status" data-stream={streamState}>
          {streamState === 'live' ? '实时监听中' : streamState === 'retrying' ? '正在重连' :
            streamState === 'failed' ? '连接失败' : '正在连接'}
        </span>
        {alerts.supported && <button type="button" className="hunt-alerts" aria-pressed={alerts.enabled}
          disabled={alerts.asking} onClick={alerts.toggle} title="当前列表有新上报时发送系统通知">
          {alerts.enabled ? <BellRing size={16}/> : <Bell size={16}/>}通知
        </button>}
        {alerts.supported && catalog?.can_test_notifications &&
          <button type="button" disabled={alerts.asking} onClick={alerts.test}>测试通知</button>}
        <button type="button" disabled={busy} onClick={refresh} title="立即刷新" aria-label="立即刷新">
          <RefreshCw size={15}/>{busy ? '刷新中…' : '立即刷新'}
        </button>
      </div>
    </div>
    {alerts.message && <div role="status" className="hunt-error">{alerts.message}</div>}
    {catalog?.can_test_notifications && <HuntPush access={alerts.access} requestAccess={alerts.requestAccess}
      requireLogin={requireLogin} refresh={refresh}/>}
    {error && <div role="alert" className="hunt-error">{error}
      <button onClick={refresh}>重试</button>{current && <button onClick={() => chooseWorlds([])}>恢复默认服</button>}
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
      <span>狩猎怪 / {worldIds.length > 1 && '服务器 / '}地区</span><span>版本</span>
      <button onClick={() => setDescending(!descending)} aria-label={`刷新进度，当前${descending ? '降序' : '升序'}`}>
        刷新进度 {descending ? <ArrowDown size={16}/> : <ArrowUp size={16}/>}
      </button><span>触发开始</span><span>必定触发</span>
    </div>
    {!targets.length && (data || !error) && <div className="hunt-empty" role="status"><Telescope size={34}/>
      {!data ? '正在读取狩猎记录…' : !data.total && !version && !term && !source && !onlyStars && stage === '全部' ? '所选服务器近 7 天没有可计算的狩猎记录，请切换服务器或稍后刷新。'
        : <>{onlyStars && !stars.size ? '点击狩猎怪旁的星标，在此设备收藏分线。' : '没有符合条件的狩猎怪。'}<button onClick={clearFilters}>清除筛选</button></>}
    </div>}
    {!!targets.length && offset !== undefined && <Rows targets={targets} offset={offset} visible={visible}
      descending={descending} expanded={expanded} setExpanded={setExpanded} stars={stars} toggleStar={toggleStar}/>}
    <div className="hunt-note">本地时间 · 倒计时为小时:分钟<span>近 7 天狩猎记录 · 同分线取所选来源最新上报</span></div>
  </section>
}

type HuntTarget = {
  target: Target; id: string; server: string; history: [Source, Report][]; origin: Source; report: Report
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
  const { target, id: key, server, history, origin, report } = row
  const { name, instance, rank, zone, info } = target
  const { spawn, pop, base, killed } = report
  const line = instance === null ? '分线未知' : `${instance} 线`
  return <article className="hunt-item">
    <button className="hunt-star" aria-pressed={starred} aria-label={`${starred ? '取消收藏' : '收藏'}${server ? `${server} · ` : ''}${name} ${line}`} onClick={() => toggleStar(key)}>
      <Star size={21} fill={starred ? 'currentColor' : 'none'}/>
    </button>
    <button className="hunt-row hunt-columns" aria-expanded={open} onClick={() => setExpanded(open ? '' : key)}>
      <span className="hunt-name"><b>{rank}</b><span><strong>{name}</strong>
        {server && <span className="hunt-server">{server}</span>}<small>{zone} · {line}</small>
      </span></span>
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
      {server && <div><b>所在服务器</b>{server} · {zone} · {line}</div>}
      <div><b>触发条件</b>{info || '暂无公开条件'}</div>
      <div><b>计时依据</b>{base > killed ? '维护后首次刷新' : `${sources[origin]} 上报记录`} · <Timestamp time={base}/></div>
      <div><b>最近上报</b>{history.map(([id, event]) => <span key={id} className={origin === id ? 'hunt-current' : ''}>{sources[id]} <Timestamp time={event.killed}/></span>)}</div>
    </div>}
  </article>
})
