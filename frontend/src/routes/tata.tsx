import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router'
import { loadDirectory } from './directory'
import {
  ArrowUpRight, BadgeCheck, BookOpen, Check, ChevronRight, Copy, Fish, LifeBuoy,
  MessageCircle, RefreshCw, Search, Shell, Users, X,
} from 'lucide-react'
import './tata.css'

const feedback = 'https://qm.qq.com/q/aHiuHAboeQ'
// The two public invitation routes from ffxivbot/views/redirect.py refer to one bot.
const officialQQ = '2854203480'
const inviteGroup = `https://qun.qq.com/qunpro/robot/qunshare?robot_uin=${officialQQ}`
const inviteGuild = 'https://qun.qq.com/qunpro/robot/share?robot_appid=102006036'
const sections = [['', '獭獭列表'], ['use', '使用指南']] as const

interface Bot {
  name: string
  user_id: string
  auto_accept_friend: boolean
  auto_accept_invite: boolean
}

function CopyButton({ value }: { value: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'manual'>('idle')
  useEffect(() => {
    if (state === 'idle') return
    const timer = window.setTimeout(() => setState('idle'), 3000)
    return () => window.clearTimeout(timer)
  }, [state])
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setState('copied')
    } catch {
      setState('manual')
    }
  }
  return <button className="tata-copy" onClick={copy} aria-live="polite" aria-label={state === 'idle' ? `复制 ${value}` : undefined}>
    {state === 'copied' ? <Check /> : <Copy />}
    {state === 'copied' ? '已复制' : state === 'manual' ? '请手动复制' : '复制'}
  </button>
}

function Invitations() {
  return <div className="tata-actions">
    <a className="tata-primary" href={inviteGroup} target="_blank" rel="noopener noreferrer"><Users />邀请到 QQ 群</a>
    <a className="tata-secondary" href={inviteGuild} target="_blank" rel="noopener noreferrer"><MessageCircle />邀请到 QQ 频道</a>
  </div>
}

function CommunityCard({ bot }: { bot: Bot }) {
  return <article className="tata-community-card">
    <span className="tata-icon"><Fish /></span>
    <div className="tata-identity">
      <strong>{bot.name}</strong>
      <div className="tata-id">QQ <span>{bot.user_id}</span><CopyButton value={bot.user_id} /></div>
    </div>
    <div className="tata-flags">
      <span>{bot.auto_accept_friend ? '自动通过好友' : '好友需确认'}</span>
      <span>{bot.auto_accept_invite ? '自动接受群邀请' : '群邀请需确认'}</span>
    </div>
  </article>
}

function Directory({ query, update }: { query: string, update: (key: 'view' | 'q', value: string) => void }) {
  const [bots, setBots] = useState<Bot[] | 'loading' | 'error'>('loading')
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    const { controller, result } = loadDirectory()
    let active = true
    result.then(data => {
      if (active) setBots(Array.isArray(data) ? data : 'error')
    })
    return () => { active = false; controller.abort() }
  }, [revision])

  const keyword = query.trim().toLowerCase()
  const official = `官方 獭獭小助手 otterbot qq群 qq频道 ${officialQQ}`.includes(keyword)
  const matches = Array.isArray(bots) ? bots.filter(bot =>
    `${bot.name} ${bot.user_id}`.toLowerCase().includes(keyword)) : []
  return <>
    {official && <article className="tata-official">
      <div className="tata-profile">
        <img src="/tata.webp" alt="" />
        <div>
          <h2>獭獭小助手 <span className="tata-badge"><BadgeCheck />官方</span></h2>
          <p>查物品、看行情、找任务。邀请进群后，@獭獭小助手 发送指令。</p>
        </div>
      </div>
      <div className="tata-row">
        <Invitations />
        <button className="tata-text" onClick={() => update('view', 'use')}>查看指令<ChevronRight /></button>
      </div>
    </article>}
    <div className="tata-row tata-heading">
      <h2><Shell />社区獭獭{Array.isArray(bots) && <span>{matches.length}</span>}</h2>
      <button className="tata-text" disabled={bots === 'loading'} onClick={() => { setBots('loading'); setRevision(n => n + 1) }}>
        <RefreshCw />{bots === 'error' ? '重试' : '刷新'}
      </button>
    </div>
    {matches.length > 0 && <div className="tata-grid">{matches.map(bot => <CommunityCard bot={bot} key={bot.user_id} />)}</div>}
    {!matches.length && <div className="tata-status" role="status">
      {bots === 'loading' ? '正在加载公开名单…' : <>
        {bots === 'error' ? '社区名单暂时无法加载，请点击重试。' : keyword ? '没有匹配的社区獭獭。' : '目前没有公开的社区獭獭。'}
        {keyword && <button className="tata-text" onClick={() => update('q', '')}>清空搜索</button>}
      </>}
    </div>}
  </>
}

function Guide() {
  return <div className="tata-guide">
    <div>
      <h2>邀请官方獭獭</h2>
      <p>选择群聊或频道，在 QQ 中确认邀请。如果没有权限，请联系群主或管理员。</p>
      <Invitations />
      <div className="tata-actions">
        <a className="tata-text" href="https://bluefissure.github.io/OtterBot/use/" target="_blank" rel="noopener noreferrer"><BookOpen />使用文档<ArrowUpRight /></a>
        <a className="tata-text" href={feedback} target="_blank" rel="noopener noreferrer"><LifeBuoy />交流与反馈<ArrowUpRight /></a>
      </div>
    </div>
    <div>
      <h2>试试群聊指令</h2>
      <p>先在群内选择 @獭獭小助手，再粘贴指令发送。</p>
      {[[ '检查响应', '/ping' ], [ '查询物品', '/search 风之水晶' ], [ '今日运势', '/luck' ]].map(([title, value]) =>
        <div className="tata-command" key={value}><span>{title}</span><code>{value}</code><CopyButton value={value} /></div>)}
      <p>社区獭獭请先在 QQ 搜索卡片上的号码，加为好友后邀请进群。是否需要手动确认见卡片说明。</p>
    </div>
  </div>
}

export default function Tata() {
  const [params, setParams] = useSearchParams()
  const search = useRef<HTMLInputElement>(null)
  const view = sections.find(([id]) => id === params.get('view'))?.[0] ?? ''
  const query = params.get('q') ?? ''
  function update(key: 'view' | 'q', value: string) {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: key === 'q' })
    if (key === 'q' && !value) search.current?.focus()
  }
  return <section className="wrap panel tata" aria-label="獭獭目录">
    <div className="tools">
      <div className="filters">{sections.map(([id, title]) =>
        <button key={id} aria-pressed={view === id} onClick={() => update('view', id)}>{title}</button>)}</div>
      {!view && <label className="search"><Search size={18} />
        <input ref={search} aria-label="搜索獭獭" placeholder="搜索獭獭昵称或 QQ 号" value={query} onChange={event => update('q', event.target.value)} />
        {query && <button aria-label="清空搜索" onClick={() => update('q', '')}><X size={16} /></button>}
      </label>}
    </div>
    <div className="tata-content">
      {view ? <Guide /> : <Directory query={query} update={update} />}
    </div>
  </section>
}
