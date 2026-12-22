import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, ChevronDown, RefreshCw, Search, Star, Telescope, X } from 'lucide-react'
import { Choice } from '../components/ui/select'
import './hunt.css'

const sources = { bird: '银山雀', sonar: 'Sonar', manual: '手动上报' }
const sourceOptions = [
  { value: '', label: '全部来源' },
  ...Object.entries(sources).map(([value, label]) => ({ value, label })),
]
const areas: Record<number, string> = { 1: '陆行鸟', 6: '莫古力', 7: '猫小胖', 8: '豆豆柴' }
const stages = ['全部', '触发期', '冷却中'] as const
const refreshSeconds = 30
type Source = keyof typeof sources
type Report = { killed: number; base: number; spawn: number; pop: number }
type Target = {
  name: string; zone: string; instance: number | null; version: string | null
  rank: string; info: string; reports: Partial<Record<Source, Report>>
}
type Snapshot = {
  now: number; world_id: number; maintenance: number | null; targets: Target[]
  worlds: { id: number; name: string; area: number }[]
}

function stored(key: string) {
  try { return localStorage.getItem(`hunt-${key}`) } catch { return null }
}
function save(key: string, value: string) {
  try { localStorage.setItem(`hunt-${key}`, value) } catch { /* Keep session preferences in React. */ }
}
function savedStars(): Set<string> {
  try {
    const stars = JSON.parse(stored('stars') ?? '[]')
    if (Array.isArray(stars)) return new Set(stars.filter(s => typeof s === 'string'))
  } catch { /* Ignore unreadable preferences. */ }
  return new Set()
}

function useSnapshot(world: number) {
  const [snapshot, setSnapshot] = useState<Snapshot>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [tick, setTick] = useState(Date.now)
  const [received, setReceived] = useState(0)
  const [next, setNext] = useState(0)
  const [revision, setRevision] = useState(0)
  function refresh() { setRevision(n => n + 1) }
  useEffect(() => {
    const interval = window.setInterval(() => setTick(Date.now()), 1000)
    return () => window.clearInterval(interval)
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false
    let timer: number
    const deadline = window.setTimeout(() => controller.abort(), 12000)
    async function load() {
      setBusy(true)
      setError('')
      try {
        const response = await fetch(`/api/hunt${world ? `?world_id=${world}` : ''}`, {
          signal: controller.signal, cache: 'no-store',
        })
        if (controller.signal.aborted) return
        if (!response.ok) {
          setError(response.status === 404 && world ? '找不到所选服务器，请重选。' : '公共狩猎记录暂时不可用。')
          return
        }
        const data: Snapshot = await response.json()
        if (controller.signal.aborted) return
        setSnapshot(data)
        setReceived(Date.now())
      } catch {
        if (!controller.signal.aborted) setError('无法连接狩猎时钟，请检查网络后重试。')
      } finally {
        window.clearTimeout(deadline)
        if (!cancelled) {
          if (controller.signal.aborted) setError('狩猎时钟请求超时，请稍后重试。')
          const finished = Date.now()
          setBusy(false)
          setTick(finished)
          setNext(finished + refreshSeconds * 1000)
          timer = window.setTimeout(refresh, refreshSeconds * 1000)
        }
      }
    }
    load()
    return () => {
      cancelled = true
      window.clearTimeout(deadline)
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [world, revision])
  const data = !world || snapshot?.world_id === world ? snapshot : undefined
  return {
    data, worlds: snapshot?.worlds ?? [], error, busy, refresh,
    now: (data?.now ?? 0) + Math.max(0, Math.floor((tick - received) / 1000)),
    remaining: Math.max(0, Math.ceil((next - tick) / 1000)),
  }
}

const calendar = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit' })
const clock = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hourCycle: 'h23', hour: '2-digit', minute: '2-digit' })
const precise = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hourCycle: 'h23', hour: '2-digit', minute: '2-digit', second: '2-digit' })
function timestamp(time: number) {
  return <time dateTime={new Date(time * 1000).toISOString()} title={precise.format(time * 1000)}>
    <span>{calendar.format(time * 1000)}</span> {clock.format(time * 1000)}
  </time>
}
function duration(seconds: number) {
  const minutes = Math.ceil(seconds / 60)
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`
}

export default function Hunt() {
  const [world, setWorld] = useState(() => Number(stored('world')) || 0)
  const { data, worlds, error, busy, refresh, now, remaining } = useSnapshot(world)
  const [source, setSource] = useState<Source | ''>('')
  const [version, setVersion] = useState('')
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
  function chooseWorld(id: number) {
    setWorld(id)
    save('world', String(id))
    setExpanded('')
    setVersion('')
  }
  function toggleStar(key: string) {
    const next = new Set(stars)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    save('stars', JSON.stringify([...next]))
    setStars(next)
  }
  function clearFilters() {
    setSource(''); setOnlyStars(false); setQuery(''); setVersion(''); setStage('全部')
  }
  const targets = useMemo(() => data?.targets.map(target => ({
    target,
    key: `${data.world_id}:${target.zone}:${target.name}:${target.instance}`,
    history: (Object.entries(target.reports) as [Source, Report][]).sort((a, b) => b[1].killed - a[1].killed),
  })) ?? [], [data])
  const worldOptions = useMemo(() => worlds.map(w => ({
    value: String(w.id), label: areas[w.area] ? `${areas[w.area]} / ${w.name}` : w.name,
  })), [worlds])
  const versionOptions = useMemo(() => {
    const versions = new Set<string>()
    if (version) versions.add(version)
    for (const { target } of targets) if (target.version) versions.add(target.version)
    return [
      { value: '', label: '全部版本' },
      ...[...versions].sort().reverse().map(value => ({ value, label: value })),
    ]
  }, [targets, version])
  const term = query.trim().toLowerCase()
  const rows = []
  let active = 0
  for (const { target, key, history } of targets) {
    if ((onlyStars && !stars.has(key)) || (version && target.version !== version) ||
        (term && !`${target.name} ${target.zone}`.toLowerCase().includes(term))) continue
    const latest = source ? history.find(([s]) => s === source) : history[0]
    if (!latest) continue
    const [origin, report] = latest
    const { base, spawn, pop } = report
    const cooling = now < spawn
    const progress = cooling ? (now - base) / (spawn - base) : (now - spawn) / (pop - spawn)
    if (!cooling) active++
    rows.push({ target, key, history, origin, report, cooling, progress })
  }
  const counts = [rows.length, active, rows.length - active]
  const visible = rows.filter(row => stage === '全部' || row.cooling === (stage === '冷却中'))
  visible.sort((a, b) => (descending ? 1 : -1) * (Number(a.cooling) - Number(b.cooling) ||
    b.progress - a.progress || a.report.pop - b.report.pop))

  return <section className="wrap panel hunt" aria-label="公共狩猎时钟">
    <div className="hunt-controls">
      <Choice label="服务器" className="hunt-world" disabled={!worlds.length}
        value={worlds.length ? String(world || data?.world_id) : ''} onChange={value => chooseWorld(Number(value))}
        options={worlds.length ? worldOptions : [{ value: '', label: busy ? '读取服务器…' : '服务器不可用' }]} />
      <Choice label="数据来源" value={source} onChange={value => setSource(value as Source | '')} options={sourceOptions} />
      {data?.maintenance != null && <span className="hunt-maintenance">最近维护 {timestamp(data.maintenance)}</span>}
      <div className="hunt-sync">
        {data && <span className={error ? 'hunt-stale' : ''}>{precise.format(data.now * 1000)} {error ? '旧记录' : '更新'}</span>}
        <button type="button" disabled={busy} onClick={refresh} title="立即刷新" aria-label="立即刷新">
          <RefreshCw size={15}/>{busy ? '刷新中…' : `${remaining} 秒后刷新`}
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
          <input ref={search} aria-label="搜索狩猎怪或地区" placeholder="搜索狩猎怪或地区" value={query} onChange={e => setQuery(e.target.value)}/>
          {query ? <button aria-label="清空搜索" onClick={() => { setQuery(''); search.current?.focus() }}><X size={16}/></button> : <kbd>/</kbd>}
        </label>
        <Choice label="版本" value={version} onChange={setVersion} options={versionOptions} />
      </div>
    </div>
    <div className="hunt-head hunt-columns">
      <span>狩猎怪 / 地区</span><span>版本</span>
      <button onClick={() => setDescending(!descending)} aria-label={`刷新进度，当前${descending ? '降序' : '升序'}`}>
        刷新进度 {descending ? <ArrowDown size={16}/> : <ArrowUp size={16}/>}
      </button><span>触发开始</span><span>必定触发</span>
    </div>
    {!visible.length && (data || !error) && <div className="hunt-empty" role="status"><Telescope size={34}/>
      {!data ? '正在读取公共记录…' : !data.targets.length ? '该服近 14 天没有可计算的公共记录，请切换服务器或稍后刷新。'
        : <>{onlyStars && !stars.size ? '点击狩猎怪旁的星标，在此设备收藏分线。' : '没有符合条件的狩猎怪。'}<button onClick={clearFilters}>清除筛选</button></>}
    </div>}
    {visible.map(({ target, key, history, origin, report, cooling, progress }) => {
      const { name, instance, rank, zone, info } = target
      const { spawn, pop, base, killed } = report
      const line = instance === null ? '分线未知' : `${instance} 线`
      const open = expanded === key
      const starred = stars.has(key)
      return <article className="hunt-item" key={key}>
        <button className="hunt-star" aria-pressed={starred} aria-label={`${starred ? '取消收藏' : '收藏'}${name} ${line}`} onClick={() => toggleStar(key)}>
          <Star size={21} fill={starred ? 'currentColor' : 'none'}/>
        </button>
        <button className="hunt-row hunt-columns" aria-expanded={open} onClick={() => setExpanded(open ? '' : key)}>
          <span className="hunt-name"><b>{rank}</b><span><strong>{name}</strong><small>{zone} · {line}</small></span></span>
          <span className="hunt-version" data-version={target.version}>{target.version ?? '—'}</span>
          <span className={`hunt-progress${cooling ? ' is-cooling' : ''}`}>
            <span><b>{cooling ? '冷却中' : '触发期'}</b>{now >= pop ? '已达必定时间' : `${cooling ? '距开始' : '距必定'} ${duration((cooling ? spawn : pop) - now)}`}</span>
            <span className="hunt-track"><i style={{ width: `${Math.max(0, Math.min(progress, 1)) * 100}%` }}/></span>
          </span>
          <span className="hunt-time"><span>开始 </span>{timestamp(spawn)}</span>
          <span className="hunt-time"><span>必定 </span>{timestamp(pop)}</span>
          <ChevronDown size={18}/>
        </button>
        {open && <div className="hunt-detail">
          <div><b>触发条件</b>{info || '暂无公开条件'}</div>
          <div><b>计时依据</b>{base > killed ? '维护后首次刷新' : `${sources[origin]} 击杀记录`} · {timestamp(base)}</div>
          <div><b>最近上报</b>{history.map(([id, event]) => <span key={id} className={origin === id ? 'hunt-current' : ''}>{sources[id]} {timestamp(event.killed)}</span>)}</div>
        </div>}
      </article>
    })}
    <div className="hunt-note">北京时间 · 倒计时为小时:分钟 · 触发期不代表已出现<span>近 14 天公共记录 · 同分线取所选来源最新上报</span></div>
  </section>
}
