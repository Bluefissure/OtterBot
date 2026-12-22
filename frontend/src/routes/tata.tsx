import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router'
import {
  ArrowUpRight, BadgeCheck, BookOpen, Check, ChevronRight, Copy, Fish, LifeBuoy,
  MessageCircle, RefreshCw, Sailboat, Search, Shell, Users, X,
} from 'lucide-react'
import './tata.css'

const legacy = 'https://xn--v9x.net/tata/'
const docs = 'https://bluefissure.github.io/OtterBot/'
// The two public invitation routes from ffxivbot/views/redirect.py refer to one bot.
const officialQQ = '2854203480'
const inviteGroup = `https://qun.qq.com/qunpro/robot/qunshare?robot_uin=${officialQQ}`
const inviteGuild = 'https://qun.qq.com/qunpro/robot/share?robot_appid=102006036'
const sections = [
  ['', '獭獭列表'], ['use', '使用指南'], ['adopt', '领养指南'],
] as const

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

function AdoptLink() {
  return <a className="tata-primary" href={`${legacy}#botName`} target="_blank" rel="noopener noreferrer">去旧站领养 / 更新<ArrowUpRight /></a>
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
  const [bots, setBots] = useState<Bot[] | null | 'loading' | 'error'>('loading')
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 8000)
    let active = true
    async function load() {
      try {
        const response = await fetch('/api/tata', { signal: controller.signal, cache: 'no-store' })
        if (!response.ok) throw new Error('Directory unavailable')
        const data = await response.json()
        if (active) setBots(data === null || Array.isArray(data) ? data : 'error')
      } catch {
        if (active) setBots('error')
      } finally {
        window.clearTimeout(timeout)
      }
    }
    load()
    return () => {
      active = false
      controller.abort()
    }
  }, [revision])

  const keyword = query.trim().toLowerCase()
  const official = `官方 獭獭小助手 otterbot qq群 qq频道 ${officialQQ}`.includes(keyword)
  const matches = Array.isArray(bots) ? bots.filter(bot =>
    `${bot.name} ${bot.user_id}`.toLowerCase().includes(keyword)) : []
  return <>
    {official && <div className="tata-featured">
      <article className="tata-official">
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
      </article>
      {!keyword && <article className="tata-adopt">
        <div className="tata-profile">
          <span className="tata-icon"><Sailboat /></span>
          <div><h2>领养一只獭獭</h2><p>使用自己的 QQ 账号，托管 OneBot 客户端。</p></div>
        </div>
        <div className="tata-row">
          <AdoptLink />
          <button className="tata-text" onClick={() => update('view', 'adopt')}>领养指南<ChevronRight /></button>
        </div>
      </article>}
    </div>}
    <div className="tata-row tata-heading">
      <h2><Shell />社区獭獭{Array.isArray(bots) && <span>{matches.length}</span>}</h2>
      <button className="tata-text" disabled={bots === 'loading'} onClick={() => { setBots('loading'); setRevision(n => n + 1) }}>
        <RefreshCw />{bots === 'error' ? '重试' : '刷新'}
      </button>
    </div>
    {matches.length > 0 && <div className="tata-grid">{matches.map(bot => <CommunityCard bot={bot} key={bot.user_id} />)}</div>}
    {!matches.length && <div className="tata-status" role="status">
      {bots === 'loading' ? '正在加载公开名单…' : <>
        {bots === null ? '本站尚未接入社区名单，可在旧站查看。' : bots === 'error' ? '社区名单暂时无法加载，请重试或前往旧站。' : keyword ? '没有匹配的社区獭獭。' : '目前没有公开的社区獭獭。'}
        {keyword && <button className="tata-text" onClick={() => update('q', '')}>清空搜索</button>}
        {!Array.isArray(bots) && <a className="tata-text" href={legacy} target="_blank" rel="noopener noreferrer">旧站列表<ArrowUpRight /></a>}
      </>}
    </div>}
  </>
}

function Guide({ adopt }: { adopt: boolean }) {
  return <div className="tata-guide">
    <div>
      <h2>{adopt ? '用自己的 QQ 领养獭獭' : '邀请官方獭獭'}</h2>
      {adopt ? <>
        <p>旧版 OneBot 需要自行运行客户端。只想在 QQ 群里查询游戏资料？直接邀请官方獭獭即可。</p>
        <AdoptLink />
      </> : <>
        <p>选择群聊或频道，在 QQ 中确认邀请。如果没有权限，请联系群主或管理员。</p>
        <Invitations />
      </>}
      <div className="tata-actions">
        <a className="tata-text" href={`${docs}${adopt ? 'adopt' : 'use'}/`} target="_blank" rel="noopener noreferrer"><BookOpen />{adopt ? '领养文档' : '使用文档'}<ArrowUpRight /></a>
        <a className="tata-text" href="https://qm.qq.com/q/aHiuHAboeQ" target="_blank" rel="noopener noreferrer"><LifeBuoy />交流与反馈<ArrowUpRight /></a>
      </div>
    </div>
    {adopt ? <ol>
      <li><strong>准备账号和设备</strong><p>准备独立的 QQ 号和能保持联网的电脑。每位领养人最多领养两只，名额以旧站为准。</p></li>
      <li><strong>在旧站填写「领养/更新机器人」</strong><p>填写昵称、机器人 QQ、主人 QQ 和独立的 Access Token。妥善保管，不要发到群里。按需开启自动通过好友或群邀请。</p></li>
      <li><strong>连接并管理</strong><p>使用反向 WebSocket 时留空 Http API Post URL。在旧站列表下载对应配置，启动客户端并保持在线。更新、隐藏或删除都需原 Token。</p></li>
    </ol> : <div>
      <h2>试试群聊指令</h2>
      <p>先在群内选择 @獭獭小助手，再粘贴指令发送。</p>
      {[[ '检查响应', '/ping' ], [ '查询物品', '/search 风之水晶' ], [ '今日运势', '/luck' ]].map(([title, value]) =>
        <div className="tata-command" key={value}><span>{title}</span><code>{value}</code><CopyButton value={value} /></div>)}
      <p>社区獭獭请先在 QQ 搜索卡片上的号码，加为好友后邀请进群。是否需要手动确认见卡片说明。</p>
    </div>}
  </div>
}

export default function Tata() {
  const [params, setParams] = useSearchParams()
  const view = sections.find(([id]) => id === params.get('view'))?.[0] ?? ''
  const query = params.get('q') ?? ''
  function update(key: 'view' | 'q', value: string) {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: key === 'q' })
  }
  return <section className="wrap panel tata" aria-label="獭獭目录">
    <div className="tools">
      <div className="filters">{sections.map(([id, title]) =>
        <button key={id} aria-pressed={view === id} onClick={() => update('view', id)}>{title}</button>)}</div>
      {!view && <label className="search"><Search size={18} />
        <input aria-label="搜索獭獭" placeholder="搜索獭獭昵称或 QQ 号" value={query} onChange={event => update('q', event.target.value)} />
        {query && <button aria-label="清空搜索" onClick={() => update('q', '')}><X size={16} /></button>}
      </label>}
    </div>
    <div className="tata-content">
      {view ? <Guide adopt={view === 'adopt'} /> : <Directory query={query} update={update} />}
    </div>
  </section>
}
