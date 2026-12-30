import { useEffect, useState } from 'react'
import { ArrowDown, ArrowUp, ChevronDown, Timer } from 'lucide-react'
import { expires, type Row, type Snapshot, type View } from './fateData'

const date = new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit' })
const clock = new Intl.DateTimeFormat('zh-CN', { hourCycle: 'h23', hour: '2-digit', minute: '2-digit' })
const precise = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium', hourCycle: 'h23' })
const statusText = { active: '进行中', completed: '已完成', failed: '未成功', unknown: '状态未知' }
const sourceNames: Record<string, string> = { bird: '银山雀', sonar: 'Sonar', 'bird-http': '银山雀对账' }
const sortLabels = { clock: '上次确认完成', active: '预计结束', history: '结束 / 最近目击' }
const otherLabels = { clock: '参考刷新窗口', active: '最近目击', history: '开始时间' }
const emptyText = { clock: '没有符合条件的特殊 FATE。', active: '暂无符合条件的进行中场次。', history: '暂无符合条件的历史记录。' }

function Time({ time, full }: { time: number | null; full?: boolean }) {
  if (time === null) return <>未知</>
  const value = new Date(time * 1000)
  const label = precise.format(value)
  return <time dateTime={value.toISOString()} title={label}>
    {full ? label : <><span>{date.format(value)}</span>{clock.format(value)}</>}
  </time>
}

function duration(seconds: number) {
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor(seconds % 3600 / 60)
  return [hours && `${hours} 小时`, minutes && `${minutes} 分钟`].filter(Boolean).join(' ') || '不到 1 分钟'
}

function Window({ row, now }: { row: Row; now: number }) {
  const { window_start: start, window_end: end, window_min: min, window_max: max } = row
  if (start == null && end == null) {
    if (min == null && max == null) return <>未知</>
    return <>完成后 {min != null && duration(min)}{min != null && max != null && ' 至 '}
      {max != null && duration(max)}{min == null ? '内' : max == null ? '起' : ''}</>
  }
  return <>
    {start != null && <span><Time time={start}/> 起</span>}
    {end != null && <span><Time time={end}/> 止</span>}
    {end != null && now >= end ? <small>已过参考窗口</small> : start != null && now >= start && <small>已进入参考窗口</small>}
  </>
}

function Detail({ row }: { row: Row }) {
  return <div className="fate-detail">
    <div><strong>触发说明</strong>{row.trigger || '未知'}</div>
    {row.id && <>
      <div>
        <span>开始 <Time time={row.started_at} full/></span>
        <span>预计结束 <Time time={row.ends_at} full/></span>
        <span>实际结束 <Time time={row.ended_at} full/></span>
      </div>
      <div>
        <span>首次目击 <Time time={row.first_seen} full/></span>
        <span>最近目击 <Time time={row.last_seen} full/></span>
        <span>来源 {row.source.split(',').map(name => sourceNames[name] ?? '未知').join('、')}</span>
      </div>
    </>}
  </div>
}

function Occurrence({ row, view, now, world }: { row: Row; view: View; now: number; world: string }) {
  const [open, setOpen] = useState(false)
  const end = expires(row)
  const status = row.status === 'active' && end != null && end <= now ? 'unknown' : row.status
  const remaining = row.ends_at == null ? null : row.ends_at - now
  return <div className="hunt-item">
    <button className="hunt-row fate-grid" aria-expanded={open} onClick={() => setOpen(!open)}>
      <span className="fate-title">
        <span><strong>{row.nickname}</strong><span className="hunt-server">{world} · {row.instance ? `${row.instance} 线` : '分线未知'}</span></span>
        <span>{row.name}</span>
        <small>{row.zone || '地区未知'}{row.x != null && row.y != null && ` · X: ${row.x} Y: ${row.y}`}</small>
      </span>
      <span className="hunt-version" data-version={row.version}>{row.version}</span>
      <span className="fate-state" data-status={status}>
        <span>{row.id ? statusText[status] : '暂无记录'}</span>
        {row.progress != null ? <><strong>{row.progress}%</strong>
          {status === 'active' && <span className="hunt-track"><i style={{ width: `${row.progress}%` }}/></span>}
        </> : status === 'active' && <small>进度未知</small>}
      </span>
      <span className="fate-value">
        <span className="fate-caption">{sortLabels[view]}</span>
        {view === 'clock' ? <><Time time={row.last_completed}/>
          {row.last_completed != null && row.last_completed <= now && <small>已过 {duration(now - row.last_completed)}</small>}</>
          : view === 'active' ? <><Time time={row.ends_at}/>
            {remaining != null && remaining > 0 && <small>剩余 {Math.floor(remaining / 60)}:{String(remaining % 60).padStart(2, '0')}</small>}</>
            : <><Time time={row.ended_at ?? row.last_seen} full/><small>{row.ended_at == null ? '最近目击' : '实际结束'}</small></>}
      </span>
      <span className="fate-value">
        <span className="fate-caption">{otherLabels[view]}</span>
        {view === 'clock' ? <Window row={row} now={now}/>
          : view === 'active' ? <Time time={row.last_seen}/>
            : <><Time time={row.started_at} full/>{row.started_at == null && row.first_seen != null && <small>首次目击 <Time time={row.first_seen}/></small>}</>}
      </span>
      <ChevronDown size={17} aria-hidden="true"/>
    </button>
    {open && <Detail row={row}/>}
  </div>
}

export function FateHead({ view, descending, toggle }: { view: View; descending: boolean; toggle: () => void }) {
  return <div className="hunt-head fate-grid">
    <span>特殊 FATE<span> / 服务器 / 地区</span></span><span>版本</span><span>状态 / 进度</span>
    <button onClick={toggle} aria-label={`${sortLabels[view]}，当前${descending ? '降序' : '升序'}`}>
      {sortLabels[view]} {descending ? <ArrowDown size={16}/> : <ArrowUp size={16}/>}
    </button>
    <span>{otherLabels[view]}</span>
  </div>
}

export function FateRows({ data, offset, view, names, clear }: {
  data: Snapshot; offset: number; view: View; names: Map<number, string>; clear?: () => void
}) {
  const [, tick] = useState(0)
  const running = data.rows.some(row => row.status === 'active')
  useEffect(() => {
    if (!running && view !== 'clock') return
    const timer = window.setInterval(() => tick(value => value + 1), running ? 1000 : 30000)
    return () => window.clearInterval(timer)
  }, [running, view])
  const now = Math.floor((performance.now() + offset) / 1000)
  const rows = view === 'active' ? data.rows.filter(row => row.status === 'active' && (expires(row) ?? Infinity) > now) : data.rows
  if (!rows.length) return <div className="hunt-empty" role="status"><Timer size={32}/>{emptyText[view]}
    {clear && <button onClick={clear}>清除筛选</button>}
  </div>
  return rows.map(row => <Occurrence key={row.id ?? `${row.world_id}:${row.instance}:${row.target_id}`}
    row={row} view={view} now={now} world={names.get(row.world_id) ?? String(row.world_id)}/>)
}
