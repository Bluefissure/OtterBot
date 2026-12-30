import { memo, useCallback, useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import { useMatch } from 'react-router'
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronDown, Star, Telescope } from 'lucide-react'
import type { HuntAlerts } from './huntNotifications'
import { clockThrottle, deferClockQueries, watchClock, type StreamState, type Ready } from './clockStream'
import { ClockStore, selection, targetKey, type Snapshot, type Source, type Target, type Report } from './clockStore'
import { ClockActions, PushPanel, usePush, type PushFilters } from './huntPush'
import { ClockSwitch } from './ClockSwitch'
import { HuntWorlds } from './huntWorlds'
import { LoginRequired } from '../components/login-required'
import { SearchField } from '../components/ui/search-field'
import { Choice } from '../components/ui/select'
import { ToggleGroup } from '../components/ui/toggle-group'
import './hunt.css'

const sources = { bird: '银山雀', sonar: 'Sonar', manual: '手动上报' }
const sourceOptions = [
  { value: '', label: '全部来源' },
  ...Object.entries(sources).map(([value, label]) => ({ value, label })),
]
const stages = ['全部', '触发期', '冷却中'] as const
const columns = [
  ['version', '版本'], ['progress', '刷新进度'], ['spawn', '触发开始'], ['pop', '必定触发'],
] as const
type SortColumn = typeof columns[number][0]
const versionOrder = new Intl.Collator('zh-CN', { numeric: true })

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

function useSnapshot(filters: PushFilters, resolveWorlds: (ids: number[]) => void,
  requireLogin: () => void, alerts: HuntAlerts, login: string | null | undefined, active: boolean) {
  const ids = filters.world_ids
  const store = useMemo(() => new ClockStore(), [login])
  const [version, redraw] = useState(0)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [visible, setVisible] = useState(!document.hidden)
  const [streamState, setStreamState] = useState<StreamState | 'delta'>('connecting')
  const watching = (active && visible) || alerts.enabled
  const match = useMemo(() => selection(filters), [filters])
  const currentMatch = useEffectEvent((target: Target) => match(target))
  const onResolveWorlds = useEffectEvent(resolveWorlds)
  const request = useRef<(() => void) | null>(null)
  function refresh() { request.current?.() }

  const publish = useEffectEvent((changes: ReturnType<ClockStore['snapshot']>) => {
    redraw(n => n + 1)
    if (!alerts.enabled) return
    for (const { target: t, killed } of changes) {
      const line = t.instance === null ? '' : ` · ${t.instance} 线`
      const server = store.catalog.find(w => w.id === t.world_id)?.name
      const key = targetKey(t)
      void alerts.notify(key, killed, `${server ?? t.world_id} · ${t.name} 已触发`, {
        body: `${t.zone}${line} · ${clock.format(killed * 1000)}`, tag: `hunt:${key}`,
      })
    }
  })

  useEffect(() => {
    const change = () => setVisible(!document.hidden)
    document.addEventListener('visibilitychange', change)
    return () => document.removeEventListener('visibilitychange', change)
  }, [])

  useEffect(() => {
    store.retain(ids)
    if (!watching || login === undefined) return
    let stopped = false
    let controller: AbortController | undefined
    let pending = false
    let timer: number | undefined
    let expected: Ready | undefined
    const headers = new Headers({ 'Content-Type': 'application/json', 'X-Otter-Stream': '2' })
    if (login) headers.set('X-Otter-Login', login)
    const body = JSON.stringify(ids.length ? { world_ids: ids } : {})
    const throttle = clockThrottle()
    function schedule(delay = 0) {
      if (stopped) return
      if (controller) { pending = true; return }
      window.clearTimeout(timer)
      timer = window.setTimeout(load, delay)
    }
    async function load() {
      if (stopped) return
      const wait = throttle()
      if (wait) return schedule(wait)
      const atStart = expected
      const attempt = controller = new AbortController()
      const deadline = window.setTimeout(() => attempt.abort(), 12000)
      setBusy(true)
      let retry: number | undefined = 30000
      try {
        const response = await fetch('/api/hunt', {
          method: 'POST', headers, body,
          signal: attempt.signal, cache: 'no-store', credentials: 'same-origin',
        })
        if (stopped) return
        if (response.status === 401) return requireLogin()
        if (!response.ok) {
          if (response.status === 429) { deferClockQueries(response); retry = 0 }
          if (response.status === 404 && ids.length) onResolveWorlds([])
          else setError('狩猎记录暂时不可用。')
          return
        }
        const data: Snapshot = await response.json()
        if (stopped) return
        if (expected && expected !== atStart && data.epoch !== expected.epoch) {
          pending = true
          return
        }
        publish(store.snapshot(data, currentMatch))
        if (!ids.length) onResolveWorlds(data.world_ids)
        if (expected && !store.covers(expected, ids) && expected.epoch === data.epoch) pending = true
        setError('')
        retry = undefined
      } catch {
        if (!stopped) setError(attempt.signal.aborted ? '狩猎时钟请求超时，请稍后重试。' : '无法连接狩猎时钟，请检查网络后重试。')
      } finally {
        window.clearTimeout(deadline)
        controller = undefined
        if (!stopped) {
          setBusy(false)
          if (pending || retry !== undefined) schedule(pending ? 0 : retry)
          pending = false
        }
      }
    }
    request.current = schedule
    setStreamState('connecting')
    setError('')
    // The default-world response already populated this selection. A v2 ready
    // will check it; endpoints without a stream still need an immediate query.
    if (!ids.length || !store.hasWorlds(ids) || !window.ReadableStream) schedule()
    else setBusy(false)
    const close = ids.length ? watchClock(ids.join(','), login, signal => {
      if (stopped) return
      if (typeof signal === 'object') {
        if (signal.type === 'ready') {
          expected = signal
          setStreamState('delta')
          if (!controller && !store.covers(signal, ids)) schedule()
        } else {
          const changes = store.delta(signal, currentMatch)
          if (changes === null) schedule()
          else publish(changes)
        }
      } else if (signal === 'unauthorized') requireLogin()
      else if (signal === 'reset' || signal === 'update') schedule()
      else {
        expected = undefined
        setStreamState(signal)
        if (signal === 'live') schedule()
      }
    }) : undefined
    return () => {
      stopped = true
      request.current = null
      window.clearTimeout(timer)
      controller?.abort()
      close?.()
    }
  }, [ids, watching, login, requireLogin, store])
  const connected = streamState === 'live' || streamState === 'delta'

  useEffect(() => {
    if (!watching || !ids.length || connected) return
    const fallback = window.setInterval(refresh, 30000)
    return () => window.clearInterval(fallback)
  }, [watching, ids, connected])

  const data = useMemo(() => store.view(ids, match), [store, ids, match, version])
  useEffect(() => {
    if (!watching || !data) return
    // A live v2 feed schedules expiry itself, including maintenance changes.
    const expiry = streamState === 'delta' ? Infinity : data.expiry
    const boundary = Math.min(data.next, expiry)
    if (!Number.isFinite(boundary)) return
    const timer = window.setTimeout(() => {
      if (boundary === expiry) refresh()
      else redraw(n => n + 1)
    }, Math.max(1, boundary * 1000 - data.offset - performance.now()))
    return () => window.clearTimeout(timer)
  }, [watching, data, streamState])
  return { data, offset: data?.offset, visible, streamState: error ? 'failed' : connected ? 'live' : streamState,
    canTest: store.canTest, catalog: data, worlds: store.catalog, error, busy, refresh }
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
  const fate = !!useMatch('/fate/')
  const watching = active || fate
  const [session, setSession] = useState<'idle' | 'watching' | 'denied'>('idle')
  const [generation, setGeneration] = useState(0)
  const requireLogin = useCallback(() => setSession('denied'), [])
  useEffect(() => {
    function changed(event: StorageEvent) {
      if (event.key !== 'otter-signed-in' && event.key !== 'otter-session-change') return
      setGeneration(value => value + 1)
      if (event.newValue === '0') requireLogin()
      else if (watching) setSession('watching')
    }
    window.addEventListener('storage', changed)
    return () => window.removeEventListener('storage', changed)
  }, [watching, requireLogin])
  useEffect(() => {
    if (watching && session === 'idle') setSession('watching')
    if (!watching && session === 'denied') setSession('idle')
  }, [watching, session])
  if (session === 'denied') return active ? <LoginRequired returnTo="/hunt/" /> : null
  if (!watching && session === 'idle') return null
  return <Clock key={generation} active={active} requireLogin={requireLogin}/>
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
  const [sort, setSort] = useState<{ column: SortColumn; descending: boolean }>({ column: 'progress', descending: true })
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
  const filters = useMemo<PushFilters>(() => {
    let keys: string[] | undefined
    if (favorites) {
      const selected = new Set(worldIds)
      keys = [...favorites].filter(key => selected.has(parseInt(key, 10))).slice(0, 2048)
    }
    return { world_ids: worldIds, version: version || undefined, source: source || undefined,
      query: term || undefined, favorites: keys }
  }, [worldIds, version, source, term, favorites])
  const alerts = usePush('filters', filters, active, requireLogin, () => refresh())
  // A different tab may own the effective notification range. Never replace it with this page's defaults.
  const separate = alerts.enabled && alerts.different
  useSnapshot(alerts.localRange?.filters ?? filters, chooseWorlds, requireLogin,
    { ...alerts, enabled: separate }, alerts.device?.login, false)
  const { data, catalog, worlds, canTest, error, busy, refresh, offset, visible, streamState } =
    useSnapshot(filters, chooseWorlds, requireLogin, { ...alerts, enabled: alerts.enabled && !separate },
      alerts.device === undefined ? undefined : alerts.device?.login || null, active)
  function describe(scope: PushFilters) {
    const ids = scope.world_ids
    const first = worlds.find(world => world.id === ids[0])?.name ?? ids[0]
    const servers = ids.length === 1 ? first : `${first} 等 ${ids.length} 服`
    return [servers, scope.version, scope.source && sources[scope.source as Source],
      scope.query && `“${scope.query}”`, scope.favorites && `仅收藏 ${scope.favorites.length} 条`].filter(Boolean).join(' · ')
  }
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
      if (stage !== '全部' && (latest[1].spawn > data.now) !== (stage === '冷却中')) continue
      const server = data.world_ids.length > 1 ? names.get(target.world_id) ?? String(target.world_id) : ''
      rows.push({ target, id: targetKey(target), server, history, origin: latest[0], report: latest[1] })
    }
    // Only progress changes with the clock. Sort the other columns once per selection or update.
    const { column, descending } = sort
    const direction = descending ? -1 : 1
    if (column === 'version') {
      rows.sort((a, b) => {
        const left = a.target.version, right = b.target.version
        if (!left || !right) return Number(!left) - Number(!right)
        return direction * versionOrder.compare(left, right)
      })
    } else if (column !== 'progress') {
      rows.sort((a, b) => direction * (a.report[column] - b.report[column]))
    }
    return rows
  }, [active, data, source, stage, sort])
  const versionOptions = useMemo(() => {
    const available = new Set(catalog?.versions)
    if (version) available.add(version)
    return [
      { value: '', label: '全部版本' },
      ...[...available].sort(versionOrder.compare).reverse().map(value => ({ value, label: value })),
    ]
  }, [catalog, version])
  if (!active) return null
  const counts = data?.counts ?? [0, 0, 0]

  return <section className="wrap panel hunt" aria-label="狩猎时钟">
    <ClockSwitch/>
    <div className="hunt-controls">
      <HuntWorlds worlds={worlds} ids={worldIds} busy={busy} onChange={chooseWorlds}/>
      <Choice label="数据来源" value={source} onChange={value => setSource(value as Source | '')} options={sourceOptions} />
      {data?.maintenance != null && <span className="hunt-maintenance">最近维护 <Timestamp time={data.maintenance}/></span>}
      <ClockActions push={alerts} busy={busy} refresh={refresh}>
        <span role="status" data-stream={streamState}>
          {streamState === 'live' ? '实时监听中' : streamState === 'retrying' ? '正在重连' :
            streamState === 'failed' ? '连接失败' : '正在连接'}
        </span>
      </ClockActions>
    </div>
    <PushPanel push={alerts} admin={canTest} describe={describe}/>
    {error && <div role="alert" className="hunt-error">{error}
      <button onClick={refresh}>重试</button>{current && <button onClick={() => chooseWorlds([])}>恢复默认服</button>}
      <a href="https://xn--v9x.net/hunt/sonar/">访问旧站时钟</a>
    </div>}
    <div className="hunt-filters">
      <div className="hunt-tabs">
        <ToggleGroup label="狩猎状态" options={stages} value={stage} onChange={setStage}>
          {(name, i) => <>{name} <span className="hunt-count">{counts[i]}</span></>}
        </ToggleGroup>
        <button type="button" className="hunt-only" aria-label="只看收藏" title="只看收藏"
          aria-pressed={onlyStars} onClick={() => setOnlyStars(!onlyStars)}>
          <Star size={17} aria-hidden="true" fill={onlyStars ? 'currentColor' : 'none'}/><span>只看收藏</span>
        </button>
      </div>
      <div className="hunt-find">
        <SearchField label="搜索狩猎怪或地区" value={query} onChange={setQuery}/>
        <Choice label="版本" value={version} onChange={chooseVersion} options={versionOptions} />
      </div>
    </div>
    <div className="hunt-head hunt-columns">
      <span>狩猎怪 / {worldIds.length > 1 && '服务器 / '}地区</span>
      {columns.map(([column, label]) => {
        const selected = sort.column === column
        const descending = selected ? !sort.descending : column === 'version' || column === 'progress'
        const Icon = !selected ? ArrowUpDown : sort.descending ? ArrowDown : ArrowUp
        return <button key={column} aria-pressed={selected}
          aria-label={selected ? `${label}，当前${sort.descending ? '降序' : '升序'}` : `${label}，按${descending ? '降序' : '升序'}排列`}
          onClick={() => setSort({ column, descending })}>
          {label}<Icon size={15} aria-hidden="true"/>
        </button>
      })}
    </div>
    {!targets.length && (data || !error) && <div className="hunt-empty" role="status"><Telescope size={34}/>
      {!data ? '正在读取狩猎记录…' : !data.total && !version && !term && !source && !onlyStars && stage === '全部' ? '所选服务器近 7 天没有可计算的狩猎记录，请切换服务器或稍后刷新。'
        : <>{onlyStars && !stars.size ? '点击狩猎怪旁的星标，在此设备收藏分线。' : '没有符合条件的狩猎怪。'}<button onClick={clearFilters}>清除筛选</button></>}
    </div>}
    {!!targets.length && offset !== undefined && <Rows targets={targets} offset={offset} visible={visible}
      progressOrder={sort.column === 'progress' ? (sort.descending ? 1 : -1) : 0}
      expanded={expanded} setExpanded={setExpanded} stars={stars} toggleStar={toggleStar}/>}
    <div className="hunt-note">本地时间 · 倒计时为小时:分钟<span>近 7 天狩猎记录 · 同分线取所选来源最新上报</span></div>
  </section>
}

type HuntTarget = {
  target: Target; id: string; server: string; history: [Source, Report][]; origin: Source; report: Report
}
type Actions = { setExpanded: (id: string) => void; toggleStar: (id: string) => void }

function Rows({ targets, offset, visible, progressOrder, expanded, setExpanded, stars, toggleStar }: Actions & {
  targets: HuntTarget[]; offset: number; visible: boolean; progressOrder: number; expanded: string; stars: Set<string>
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
  if (progressOrder) rows.sort((a, b) => progressOrder * (Number(a.cooling) - Number(b.cooling) ||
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
