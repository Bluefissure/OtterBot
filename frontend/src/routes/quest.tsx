import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { Crosshair, Download, ExternalLink, Minus, Plus, X } from 'lucide-react'
import { Button, IconButton } from '../components/ui/button'
import { Pagination } from '../components/ui/pagination'
import { SearchField } from '../components/ui/search-field'
import { Choice } from '../components/ui/select'
import { ToggleGroup } from '../components/ui/toggle-group'
import { layout, type Direction, type Graph, type Quest } from './questGraph'
import './quest.css'

const kind = (q: Quest) => `${q.main ? '主线' : '支线'}${q.retired ? ' · 已废弃' : ''}`
const title = (q: Quest) => q.wiki.startsWith(`${q.name}（`) ? q.wiki : q.name
const wikiUrl = (q: Quest) => `https://ff14.huijiwiki.com/wiki/任务:${encodeURIComponent(q.wiki || q.name)}`

type Results = { items: (Quest & { prerequisites: string[] })[]; total: number }
type Pair = { start?: Quest; end?: Quest }
const filters: Record<string, string> = { all: '全部', main: '主线', side: '支线' }
const kinds = Object.keys(filters)
const modes = ['single', 'path']

function useQuestRequest<T>(url: string, delay = 0) {
  const [result, setResult] = useState<{ url: string; data?: T; error?: string }>()
  const [attempt, retry] = useState(0)
  useEffect(() => {
    if (!url) return
    const controller = new AbortController()
    const { signal } = controller
    const timer = window.setTimeout(async () => {
      try {
        const response = await fetch(url, { signal })
        const body = await response.json()
        if (signal.aborted) return
        if (response.ok) setResult({ url, data: body })
        else setResult({ url, error: typeof body.detail === 'string' ? body.detail : '任务查询失败' })
      } catch {
        if (!signal.aborted) setResult({ url, error: '任务资料暂不可用' })
      }
    }, delay)
    return () => { clearTimeout(timer); controller.abort() }
  }, [url, delay, attempt])
  const current = result?.url === url ? result : undefined
  return {
    data: current?.data,
    previous: result?.data,
    error: current?.error && <div role="alert" className="qp-row">{current.error}
      <Button onClick={() => { setResult(undefined); retry(n => n + 1) }}>重新加载</Button>
    </div>,
  }
}

function QuestFilters({ filter, change, path = false }: {
  filter: string; change: (value: string) => void; path?: boolean
}) {
  const label = path ? '整条路径的任务分类' : '任务分类'
  return <ToggleGroup label={label} options={kinds} value={filter} onChange={change}>
    {key => filters[key]}
  </ToggleGroup>
}

function QuestPicker({ label, selected, onPick, onClear, filter, change, shortcut }: {
  label?: string; selected?: Quest; onPick: (quest: Quest) => void; onClear?: () => void
  filter: string; change?: (value: string) => void; shortcut?: boolean
}) {
  const [query, search] = useState('')
  const [browse, setBrowse] = useState(false)
  const [page, paginate] = useState(1)
  const term = query.trim().replace(/^#/, '')
  const params = new URLSearchParams({ q: term, kind: filter, page: String(page) })
  const url = term || (browse && filter !== 'all') ? `/api/quest/search?${params}` : ''
  useEffect(() => { paginate(1) }, [filter])
  const { data, error } = useQuestRequest<Results>(url, term ? 220 : 0)
  const placeholder = label ? `搜索${label}任务名或 ID` : '搜索任务名或 ID'
  const pages = data ? Math.ceil(data.total / 6) : 0

  function reset() {
    search(''); setBrowse(false); paginate(1)
  }
  function choose(quest: Quest) {
    reset()
    onPick(quest)
  }

  return <div className="qp-picker">
    {label && <div className="qp-choice"><b>{label}</b>
      {selected ? <>
        <strong>{title(selected)} <small>#{selected.id}</small></strong>
        <Button variant="ghost" aria-label={`清除${label}`} onClick={() => { reset(); onClear?.() }}><X size={16}/>清除</Button>
      </> : '请选择任务'}
    </div>}
    <div className="qp-row qp-search">
      <SearchField label={placeholder} value={query} shortcut={shortcut}
        onChange={value => { search(value); paginate(1) }}
        inputProps={{
          type: 'search', maxLength: 128,
          onFocus: () => { if (label && filter !== 'all') setBrowse(true) },
          onKeyDown: e => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing && data?.total === 1) choose(data.items[0])
          },
        }}/>
      {change && <QuestFilters filter={filter} change={key => { change(key); setBrowse(true); paginate(1) }}/>}
    </div>
    {url && <section className="qp-list" aria-label={`${label ?? '任务'}搜索结果`}>
      <div className="qp-row">
        {error || <strong role="status">{!data ? '正在查询…' : data.total ? `${data.total} 个任务` : '没有匹配的任务，请换个关键词或分类'}</strong>}
        <Button variant="ghost" onClick={reset}>收起</Button>
        {pages > 1 && page <= pages
          ? <Pagination label={`${label ?? '任务'}搜索分页`} page={page} pages={pages} onChange={paginate}/>
          : page > 1 && <Button variant="ghost" onClick={() => paginate(page - 1)}>上一页</Button>}
      </div>
      {!!data?.items.length && <div className="qp-results">{data.items.map(q =>
        <Button key={q.id} variant="ghost" onClick={() => choose(q)}>{title(q)}
          <small>{kind(q)} #{q.id} · 前置：{q.prerequisites.join('、') || '无'}</small>
        </Button>
      )}</div>}
    </section>}
  </div>
}

function QuestIcon({ icon }: { icon?: string }) {
  if (!icon || !/^[0-9]{6}$/.test(icon)) return null
  return <img width="20" height="20" alt="" referrerPolicy="no-referrer"
    src={`https://xivapi.com/i/${icon.slice(0, 3)}000/${icon}.png`}
    onError={e => { e.currentTarget.hidden = true }}/>
}

function WikiCard({ quest }: { quest: Graph['nodes'][number] }) {
  const [heading, ...lines] = quest.tooltip
  const level = heading?.slice(quest.name.length).trim()
  return <>
    <div className="qp-wiki-title"><QuestIcon icon={quest.icons[0]}/><span>{title(quest)}</span> {level}</div>
    <small>{kind(quest)} · #{quest.id}{level && ' · 等级来自游戏数据'}</small>
    {lines.map((line, i) => {
      const patch = line.match(/^版本\s*([\d.]+)\s*(.*)$/)
      if (patch) return <div key={i}><b className="qp-patch">版本 {patch[1]}</b> <small>{patch[2]}</small></div>
      if (line.startsWith('开始位置：')) return <div key={i}>开始位置：<b className="qp-npc">{line.slice(5)}</b></div>
      if (line.includes('(X:')) return <small key={i} className="qp-coordinates">{line}</small>
      return <div key={i}>{line}</div>
    })}
    <div>前置任务（关系图）：{quest.prerequisites.join('、') || '无'}</div>
    {lines.length > 0 && <small>补充资料来自 Wiki，可能与当前版本不同。</small>}
  </>
}

export default function QuestPage() {
  const [rootId, select] = useState(65621)
  const [pair, setPair] = useState<Pair | null>(null)
  const [depth, setDepth] = useState(2)
  const [direction, setDirection] = useState<Direction>('both')
  const [zoom, scale] = useState(1)
  const [filter, change] = useState('all')
  const [tip, showTip] = useState<number>()
  const tooltip = useRef<HTMLElement>(null)
  const closeTimer = useRef<number | undefined>(undefined)
  const followUntil = useRef(0)
  const focusAfterPick = useRef<number | undefined>(undefined)
  const marker = useRef<SVGRectElement | null>(null)
  const markerTimer = useRef<number | undefined>(undefined)
  function keepTip() {
    window.clearTimeout(closeTimer.current)
    followUntil.current = 0
  }
  function leaveTip() {
    keepTip()
    // Allow time to cross the gap between the SVG node and the floating card.
    closeTimer.current = window.setTimeout(() => {
      if (!tooltip.current?.matches(':hover, :focus-within') && !svg.current?.querySelector(':focus-visible')) showTip(undefined)
    }, 350)
  }
  useEffect(() => () => {
    window.clearTimeout(closeTimer.current)
    window.clearTimeout(markerTimer.current)
  }, [])
  const pointer = useRef({ x: 0, y: 0, above: 0 })
  function positionTip(x: number, y: number, above = y) {
    pointer.current.x = x
    pointer.current.y = y
    pointer.current.above = above
    const el = tooltip.current
    if (!el) return
    const left = x + 16 + el.offsetWidth <= window.innerWidth - 8 ? x + 16 : x - 16 - el.offsetWidth
    const top = y + 18 + el.offsetHeight <= window.innerHeight - 8 ? y + 18 : above - 12 - el.offsetHeight
    el.style.transform = `translate(${Math.max(8, left)}px, ${Math.max(8, top)}px)`
  }
  const url = !pair ? `/api/quest/${rootId}?depth=${depth}&direction=${direction}&kind=${filter}`
    : pair.start && pair.end ? `/api/quest/${pair.start.id}/path/${pair.end.id}?kind=${filter}` : ''
  const { data: current, previous, error } = useQuestRequest<Graph>(url)
  const data = current ?? (!pair && previous && 'progress' in previous ? previous : undefined)
  const view = useRef<HTMLDivElement>(null)
  const svg = useRef<SVGSVGElement>(null)
  const drag = useRef<{ x: number; y: number; left: number; top: number; moved: boolean } | null>(null)
  const drawing = useMemo(() => data?.nodes.length ? layout(data.nodes) : null, [data])
  const root = data?.nodes[0]
  const hovered = tip === undefined ? undefined : drawing?.nodes.get(tip)?.quest
  const progress = data?.progress
  useLayoutEffect(() => {
    if (hovered) positionTip(pointer.current.x, pointer.current.y, pointer.current.above)
  }, [hovered])
  function center(id: number, ratio = zoom) {
    const pos = drawing?.nodes.get(id)
    const el = view.current
    // The canvas has half a viewport of scroll space on every side.
    if (el && pos) el.scrollTo((pos.x + 100) * ratio, (pos.y + 36) * ratio)
  }
  function nodeFor(id: number) {
    return svg.current?.querySelector<SVGGElement>(`g[data-quest="${id}"]`)
  }
  function locate(id: number) {
    const el = view.current
    const target = nodeFor(id)?.querySelector('rect')
    if (!el || !target) return
    showTip(undefined)
    // Fit the 200-unit node plus its highlight, even after zooming on a narrow screen.
    const ratio = Math.min(zoom, Math.floor(el.clientWidth * 10 / 208) / 10)
    if (ratio < zoom) flushSync(() => scale(ratio))
    center(id, ratio)
    const box = target.getBoundingClientRect()
    if (box.top < 4 * ratio || box.bottom > window.innerHeight - 4 * ratio) {
      el.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' })
    }
    window.clearTimeout(markerTimer.current)
    marker.current?.classList.remove('qp-located')
    marker.current?.getAnimations().forEach(animation => animation.cancel())
    marker.current = target
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      target.classList.add('qp-located')
      markerTimer.current = window.setTimeout(() => target.classList.remove('qp-located'), 1200)
      return
    }
    target.animate([
      { stroke: '#ff8618', strokeWidth: 8, offset: 0 },
      { stroke: '#ff8618', strokeWidth: 8, offset: .55 },
      { offset: 1 },
    ], 1200)
  }
  useLayoutEffect(() => { if (root) center(root.id) }, [drawing, root, zoom])
  useLayoutEffect(() => {
    if (focusAfterPick.current === undefined) return
    if (error) focusAfterPick.current = undefined
    if (!current || !root || root.id !== focusAfterPick.current) return
    focusAfterPick.current = undefined
    if (document.activeElement === document.body) nodeFor(root.id)?.focus()
  }, [current, root, error])
  function choose(q: Quest) {
    showTip(undefined)
    select(q.id)
    setPair(null)
    if (q.id === rootId) center(q.id)
  }
  function download() {
    if (!svg.current || !drawing || !root) return
    const { width, height } = drawing
    const copy = svg.current.cloneNode(true) as SVGSVGElement
    copy.setAttribute('width', String(width)); copy.setAttribute('height', String(height))
    const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(copy)], { type: 'image/svg+xml' }))
    const link = document.createElement('a')
    link.href = url; link.download = pair?.end ? `${root.id}-${pair.end.id}.svg` : `${root.name}-${root.id}.svg`; link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  return <div className="wrap panel quest-page">
    <div className="qp-row qp-modes">
      <ToggleGroup label="查询方式" options={modes} value={pair ? 'path' : 'single'}
        onChange={mode => setPair(mode === 'single' ? null : pair ?? { start: root })}>
        {mode => mode === 'single' ? '单任务展开' : '从 A 到 B'}
      </ToggleGroup>
      {pair ? <div className="qp-row">整条路径的任务分类<QuestFilters filter={filter} change={change} path/></div>
        : <div className="qp-row">
          <Choice label="流程方向" value={direction} onChange={v => setDirection(v as Direction)}
            options={[{ value:'both', label:'前置与后续' }, { value:'pre', label:'仅前置' }, { value:'next', label:'仅后续' }]}/>
          深度 <Choice label="深度" value={String(depth)} onChange={v => setDepth(Number(v))}
            options={['1','2','3','4','5','6','8','10'].map(value => ({ value, label:value }))}/>
        </div>}
    </div>
    {pair ? <div className="qp-pair">
      <QuestPicker filter={filter} label="起点 A" selected={pair.start} shortcut={!pair.start || !!pair.end}
        onClear={() => setPair({ end: pair.end })} onPick={start => setPair({ ...pair, start })}/>
      <QuestPicker filter={filter} label="终点 B" selected={pair.end} shortcut={!!pair.start && !pair.end}
        onClear={() => setPair({ start: pair.start })} onPick={end => setPair({ ...pair, end })}/>
    </div> : <QuestPicker filter={filter} change={change} onPick={choose}/>}
    {!url ? <div role="status">选好起点和终点后，自动显示从 A 到 B 的任务流程。</div>
      : error || (!data ? <div role="status">正在展开任务卷轴…</div>
        : !root || !drawing ? <div role="status">当前筛选下未找到从 A 到 B 的前置关系，请核对任务和分类。</div>
        : <>
    <div className="qp-row qp-info"><strong>{title(root)}</strong>
      {pair?.end ? <>
        <strong>→ {title(pair.end)}</strong>
        <small>{root.id === pair.end.id ? '起点与终点相同' : `共 ${drawing.nodes.size} 个相关任务（含起终点），分支不一定都要完成`}</small>
      </> : <small>{kind(root)} #{root.id}　前置 {data.pre_count} · 后续 {data.next_count}</small>}
      <a target="_blank" rel="noreferrer" href={wikiUrl(root)}>Wiki <ExternalLink size={15}/></a></div>
    {!pair && progress && <div className="qp-detail">
      <strong>{progress.version} · 《{progress.name}》{progress.remaining ? ` 最短还需 ${progress.remaining} 步` : ' 已到版本末尾'} · {progress.percentage}%</strong>
      <progress aria-label="版本主线进度" value={progress.percentage} max={100}/>
    </div>}
    <div className="qp-row qp-controls">
      <div className="qp-row qp-zoom" role="group" aria-label="缩放">
        <IconButton variant="outline" aria-label="缩小" disabled={zoom <= .3} onClick={() => scale(Math.max(.3, zoom - .1))}><Minus size={16}/></IconButton>
        <span>{Math.round(zoom * 100)}%</span>
        <IconButton variant="outline" aria-label="放大" disabled={zoom >= 2} onClick={() => scale(Math.min(2, zoom + .1))}><Plus size={16}/></IconButton>
      </div>
      <Button onClick={() => locate(root.id)}><Crosshair size={16}/>{pair ? '定位起点' : '定位当前任务'}</Button>
      {pair?.end && <Button onClick={() => locate(pair.end!.id)}><Crosshair size={16}/>定位终点</Button>}
      <Button variant="ghost" onClick={download}><Download size={16}/>导出 SVG</Button>
    </div>
    <div ref={view} className="qp-map" aria-busy={!current} onScroll={() => {
      if (!svg.current?.querySelector(':focus-visible') && !tooltip.current?.matches(':focus-within')) showTip(undefined)
    }} onPointerDown={e => {
      drag.current = null
      if (e.pointerType !== 'mouse' || e.button !== 0) return
      drag.current = { x: e.clientX, y: e.clientY, left: e.currentTarget.scrollLeft, top: e.currentTarget.scrollTop, moved: false }
    }} onPointerMove={e => {
      const d = drag.current
      if (!d || !e.buttons) return
      const x = e.clientX - d.x, y = e.clientY - d.y
      if (!d.moved && Math.hypot(x, y) < 4) return
      d.moved = true; e.currentTarget.setPointerCapture(e.pointerId); e.currentTarget.scrollTo(d.left - x, d.top - y)
    }} onPointerUp={() => { drag.current = null }} onPointerCancel={() => { drag.current = null }}>
      <svg ref={svg} width={drawing.width * zoom} height={drawing.height * zoom} viewBox={`0 0 ${drawing.width} ${drawing.height}`} fontFamily="sans-serif" textAnchor="middle">
        <defs><marker id="quest-tip" viewBox="0 0 8 8" refX="8" refY="4" markerWidth="5" markerHeight="5" orient="auto"><path d="M0 0L8 4L0 8Z" fill="#739e82"/></marker></defs>
        {Array.from(drawing.nodes.values(), a => a.quest.next.map(id => {
          const b = drawing.nodes.get(id)
          if (!b) return null
          return <path key={id} d={`M${a.x+200} ${a.y+36} C${a.x+233} ${a.y+36} ${b.x-33} ${b.y+36} ${b.x} ${b.y+36}`} fill="none" stroke="#739e82" strokeWidth="2" markerEnd="url(#quest-tip)"/>
        }))}
        {Array.from(drawing.nodes.values(), ({ x, y, quest: q }) => <g key={q.id} transform={`translate(${x} ${y})`} role="button" tabIndex={0}
          aria-label={`${title(q)} #${q.id}`} aria-controls={hovered === q ? 'qp-tooltip' : undefined}
          data-quest={q.id}
          onPointerEnter={e => {
            if (e.pointerType === 'touch' || e.buttons || tooltip.current?.matches(':focus-within') || svg.current?.querySelector(':focus-visible')) return
            keepTip()
            followUntil.current = performance.now() + 180
            positionTip(e.clientX, e.clientY)
            showTip(q.id)
          }}
          onPointerMove={e => {
            // After a short pause the card stays put so the pointer can reach it.
            const now = performance.now()
            if (hovered !== q || now >= followUntil.current) return
            followUntil.current = now + 180
            positionTip(e.clientX, e.clientY)
          }}
          onPointerLeave={leaveTip}
          onFocus={e => {
            if (!e.currentTarget.matches(':focus-visible')) return
            keepTip()
            e.currentTarget.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' })
            const box = e.currentTarget.getBoundingClientRect()
            positionTip(box.right, box.bottom, box.top)
            showTip(q.id)
          }} onBlur={leaveTip}
          onClick={() => choose(q)} onKeyDown={e => {
            if (e.key === 'Tab' && !e.shiftKey && hovered === q) {
              e.preventDefault()
              tooltip.current?.querySelector('a')?.focus()
            }
            if (e.key === 'Escape') showTip(undefined)
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault()
              if (pair || q.id !== rootId) focusAfterPick.current = q.id
              choose(q)
            }
          }}>
          <rect width="200" height="72" rx="14" stroke={q === root || q.id === pair?.end?.id ? '#d99a3f' : '#93bc9e'} strokeWidth={q === root || q.id === pair?.end?.id ? 3 : 1} fill={q === root ? '#23644d' : '#f7fcf4'}/>
          <text x="100" y="30" fontSize="15" fontWeight="bold" fill={q === root ? 'white' : '#244c40'}>{q.name.length > 12 ? q.name.slice(0,11)+'…' : q.name}</text>
          <text x="100" y="53" fontSize="12" fill={q === root ? '#ffe4a8' : '#49775c'}>{pair && q === root && '起点 A · '}{q.id === pair?.end?.id && '终点 B · '}{kind(q)} · #{q.id}</text>
        </g>)}
      </svg>
    </div>
    {hovered && <aside ref={tooltip} id="qp-tooltip" aria-label={`${title(hovered)} 任务详情`}
      onPointerEnter={keepTip} onPointerLeave={leaveTip} onFocus={keepTip} onBlur={leaveTip}
      onKeyDown={e => {
        if (e.key !== 'Escape' && e.key !== 'Tab') return
        const node = nodeFor(hovered.id)
        const destination = e.key === 'Escape' || e.shiftKey ? node : node?.nextElementSibling
        // From the last Wiki link, let the browser continue past the map.
        if (!(destination instanceof SVGGElement)) return
        e.preventDefault()
        destination.focus()
        if (e.key === 'Escape') showTip(undefined)
      }}>
      <WikiCard key={hovered.id} quest={hovered}/>
      <a href={wikiUrl(hovered)} target="_blank" rel="noopener noreferrer">查看 Wiki <ExternalLink size={14}/></a>
    </aside>}
    <small>箭头由前置指向后续 · 拖动画布，点选节点查看单任务流程{!pair && ` · 共 ${drawing.nodes.size} 个任务`}</small>
    </>)}
  </div>
}
