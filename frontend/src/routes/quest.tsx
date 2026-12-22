import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Crosshair, Download, ExternalLink, Minus, Plus, Search } from 'lucide-react'
import { indexQuests, layout, type Direction, type Quest } from './questGraph'
import './quest.css'

const kind = (q: Quest) => `${q.main ? '主线' : '支线'}${q.retired ? ' · 已废弃' : ''}`
const title = (q: Quest) => q.wiki || q.name

export default function QuestPage() {
  const [data, setData] = useState<Map<number, Quest>>()
  const [failed, setFailed] = useState(false)
  const [attempt, retry] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    fetch('/api/quest', { signal: controller.signal }).then(async response => {
      if (!response.ok) throw Error()
      const quests = indexQuests(await response.json())
      if (!quests.size) throw Error()
      if (!controller.signal.aborted) setData(quests)
    }).catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [attempt])
  return <div className="wrap panel quest-page">
    {data ? <Explorer data={data}/> : failed ? <div role="alert">任务资料暂不可用。<button onClick={() => { setFailed(false); retry(attempt + 1) }}>重新加载</button></div> : <div role="status">正在展开任务卷轴…</div>}
  </div>
}

function Explorer({ data }: { data: Map<number, Quest> }) {
  const [root, select] = useState(() => data.get(65621) ?? data.values().next().value!)
  const [query, search] = useState('')
  const [filter, change] = useState('全部')
  const [depth, setDepth] = useState(2)
  const [direction, setDirection] = useState<Direction>('both')
  const [zoom, scale] = useState(1)
  const [page, paginate] = useState(0)
  const view = useRef<HTMLDivElement>(null)
  const svg = useRef<SVGSVGElement>(null)
  const drag = useRef<{ x: number; y: number; left: number; top: number; moved: boolean } | null>(null)
  const term = query.trim().replace(/^#/, '')
  const matches = useMemo(() => {
    if (!term && filter === '全部') return []
    return Array.from(data.values()).filter(q => (filter === '全部' || filter === (q.main ? '主线' : '支线')) &&
      (q.name.includes(term) || q.wiki?.includes(term) || String(q.id) === term))
  }, [data, term, filter])
  const { nodes, width, height } = useMemo(() => layout(data, root, depth, direction), [data, root, depth, direction])
  function center() {
    const el = view.current!, pos = nodes.get(root.id)!
    el.scrollTo((pos.x + 100) * zoom - el.clientWidth / 2, (pos.y + 36) * zoom - el.clientHeight / 2)
  }
  useLayoutEffect(center, [nodes, zoom])
  function choose(q: Quest) {
    select(q); search(''); change('全部'); paginate(0)
    if (q === root) center()
  }
  function download() {
    const copy = svg.current!.cloneNode(true) as SVGSVGElement
    copy.setAttribute('width', String(width)); copy.setAttribute('height', String(height))
    const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(copy)], { type: 'image/svg+xml' }))
    const link = document.createElement('a')
    link.href = url; link.download = `${root.name}-${root.id}.svg`; link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  return <>
    <div className="qp-row">
      <label className="qp-search"><Search size={19}/><input type="search" placeholder="搜索任务名或 ID" aria-label="搜索任务名或 ID" value={query} onChange={e => { search(e.target.value); paginate(0) }} onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && matches.length === 1) choose(matches[0]) }}/></label>
      {['全部', '主线', '支线'].map(f => <button key={f} aria-pressed={filter === f} onClick={() => { change(f); paginate(0) }}>{f}</button>)}
    </div>
    {(term || filter !== '全部') && <section className="qp-list">
      <div className="qp-row"><strong role="status">{matches.length ? `${matches.length} 个任务` : '没有匹配的任务，请换个关键词或分类'}</strong>
        {page > 0 && <button onClick={() => paginate(page - 1)}>上一页</button>}
        {(page + 1) * 6 < matches.length && <button onClick={() => paginate(page + 1)}>下一页</button>}
        <button onClick={() => choose(root)}>收起</button></div>
      <div>{matches.slice(page * 6, page * 6 + 6).map(q => <button key={q.id} onClick={() => choose(q)}>{title(q)} <small>{kind(q)} #{q.id} · 前置：{q.pre.map(id => data.get(id)!.name).join('、') || '无'}</small></button>)}</div>
    </section>}
    <div className="qp-row qp-info"><strong>{title(root)}</strong><small>{kind(root)} #{root.id}　前置 {root.pre.length} · 后续 {root.next.length}</small>
      <a target="_blank" rel="noreferrer" href={`https://ff14.huijiwiki.com/wiki/任务:${encodeURIComponent(title(root))}`}>Wiki <ExternalLink size={15}/></a></div>
    <div className="qp-row qp-controls">
      <select aria-label="流程方向" value={direction} onChange={e => setDirection(e.target.value as Direction)}><option value="both">前置与后续</option><option value="pre">仅前置</option><option value="next">仅后续</option></select>
      <label>深度 <select value={depth} onChange={e => setDepth(Number(e.target.value))}>{[1,2,3,4,5,6,8,10].map(n => <option key={n}>{n}</option>)}</select></label>
      <button aria-label="缩小" disabled={zoom <= .3} onClick={() => scale(Math.max(.3, zoom - .1))}><Minus size={17}/></button>{Math.round(zoom * 100)}%
      <button aria-label="放大" disabled={zoom >= 2} onClick={() => scale(Math.min(2, zoom + .1))}><Plus size={17}/></button>
      <button aria-label="定位当前任务" title="定位当前任务" onClick={center}><Crosshair size={17}/></button>
      <button onClick={download}><Download size={16}/>导出 SVG</button>
    </div>
    <div ref={view} className="qp-map" onPointerDown={e => {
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
      <svg ref={svg} width={width * zoom} height={height * zoom} viewBox={`0 0 ${width} ${height}`} fontFamily="sans-serif" textAnchor="middle">
        <defs><marker id="quest-tip" viewBox="0 0 8 8" refX="8" refY="4" markerWidth="5" markerHeight="5" orient="auto"><path d="M0 0L8 4L0 8Z" fill="#739e82"/></marker></defs>
        {Array.from(nodes.values(), a => a.quest.next.map(id => {
          const b = nodes.get(id)
          if (!b) return null
          return <path key={id} d={`M${a.x+200} ${a.y+36} C${a.x+233} ${a.y+36} ${b.x-33} ${b.y+36} ${b.x} ${b.y+36}`} fill="none" stroke="#739e82" strokeWidth="2" markerEnd="url(#quest-tip)"/>
        }))}
        {Array.from(nodes.values(), ({ x, y, quest: q }) => <g key={q.id} transform={`translate(${x} ${y})`} role="button" tabIndex={0} onClick={() => choose(q)} onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); choose(q) } }}>
          <title>{title(q)} #{q.id}</title>
          <rect width="200" height="72" rx="14" stroke={q === root ? '#efbf64' : '#93bc9e'} strokeWidth={q === root ? 3 : 1} fill={q === root ? '#23644d' : '#f7fcf4'}/>
          <text x="100" y="30" fontSize="15" fontWeight="bold" fill={q === root ? 'white' : '#244c40'}>{q.name.length > 12 ? q.name.slice(0,11)+'…' : q.name}</text>
          <text x="100" y="53" fontSize="12" fill={q === root ? '#ffe4a8' : '#49775c'}>{kind(q)} · #{q.id}</text>
        </g>)}
      </svg>
    </div>
    <small>箭头由前置指向后续 · 拖动画布，点选任务展开新流程 · 共 {nodes.size} 个任务</small>
  </>
}
