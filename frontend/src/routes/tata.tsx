import { useEffect, useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router'
import {
  ArrowUpRight, BadgeCheck, BookOpen, Check, ChevronRight, Copy, Fish, LifeBuoy,
  MessageCircle, RefreshCw, Sailboat, Search, Shell, Users, X,
} from 'lucide-react'
import { Choice } from '../components/ui/select'
import './tata.css'

const adoptions = '/api/tata/adoptions'
const feedback = 'https://qm.qq.com/q/aHiuHAboeQ'
// The two public invitation routes from ffxivbot/views/redirect.py refer to one bot.
const officialQQ = '2854203480'
const inviteGroup = `https://qun.qq.com/qunpro/robot/qunshare?robot_uin=${officialQQ}`
const inviteGuild = 'https://qun.qq.com/qunpro/robot/share?robot_appid=102006036'
const sections = [
  ['', '獭獭列表'], ['manage', '我的领养'], ['use', '使用指南'], ['adopt', '领养指南'],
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

const adoptLink = <Link className="tata-primary" to="?view=manage">领养 / 管理<ChevronRight /></Link>

interface Adoption extends Bot {
  id: string
  public: boolean
  verified: boolean
}

function Manage() {
  const [bots, setBots] = useState<Adoption[] | 'guest' | 'error'>()
  const [editing, setEditing] = useState<Adoption>()
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      const response = await fetch(adoptions, { signal: controller.signal, cache: 'no-store' })
      if (response.status === 401) setBots('guest')
      else if (response.ok) setBots(await response.json())
      else setBots('error')
    }
    load().catch(() => { if (!controller.signal.aborted) setBots('error') })
    return () => controller.abort()
  }, [revision])

  function refresh() {
    setBots(undefined)
    setEditing(undefined)
    setError('')
    setMessage('')
    setRevision(n => n + 1)
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const payload = {
      ...(!editing && { user_id: data.get('user_id') }),
      name: data.get('name'),
      public: data.get('visibility') === 'public',
      auto_accept_friend: data.has('friend'),
      auto_accept_invite: data.has('invite'),
    }
    await save(editing, payload)
  }

  async function save(bot: Adoption | undefined, payload?: object) {
    if (!Array.isArray(bots) || busy) return
    if (bot && !payload && !confirm(`撤回「${bot.name}」的领养记录？将从本站名单移除，不会关闭客户端或删除原配置。`)) return
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const response = await fetch(bot ? `${adoptions}/${bot.id}` : adoptions, {
        method: !bot ? 'POST' : payload ? 'PUT' : 'DELETE',
        ...(payload && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }),
      })
      if (response.status === 401) {
        setBots('guest')
        return
      }
      if (!response.ok) {
        const reason = (await response.json()).detail
        setError(typeof reason === 'string' ? reason : '保存失败，请刷新后重试。')
        return
      }
      const saved: Adoption | undefined = payload ? await response.json() : undefined
      if (saved) {
        setBots(bot ? bots.map(row => row.id === bot.id ? saved : row) : [...bots, saved])
        setMessage(saved.verified ? '已更新名单可见范围。' : '已保存，请用最新申请编号联系管理员核验。')
      } else {
        setBots(bots.filter(row => row.id !== bot?.id))
        setMessage('已撤回领养记录。')
      }
      setEditing(undefined)
    } catch {
      setError('无法确认操作结果，请刷新领养记录后再试。')
    } finally {
      setBusy(false)
    }
  }

  if (!bots) return <div className="tata-status" role="status">正在读取领养记录…</div>
  if (bots === 'error') return <div className="tata-status" role="alert">无法加载领养记录。<button className="tata-text" onClick={refresh}>重试</button></div>
  if (bots === 'guest') return <div className="tata-guide">
    <div>
      <h2>登录后领养獭獭</h2>
      <p>前往个人中心，使用邮箱和密码登录，也可在启用后选择 QQ 登录。已有领养记录？请用提交时的账号登录。</p>
      <Link to="/account/" className="tata-primary">去个人中心登录<ChevronRight /></Link>
    </div>
    <div>
      <h2>领养前需要什么？</h2>
      <p>准备自己的机器人 QQ 号和能持续运行 OneBot 客户端的设备。登录不代表已核验机器人归属。</p>
      <Link className="tata-text" to="?view=adopt">查看领养指南<ChevronRight /></Link>
    </div>
  </div>

  return <>
    <div className="tata-row">
      <h2>我的领养 <span className="tata-badge">{bots.length} / 2</span></h2>
      <div className="tata-actions">
        <Link className="tata-text" to="?view=adopt">领养指南<ChevronRight /></Link>
        <button className="tata-text" disabled={busy} onClick={refresh}><RefreshCw />刷新记录</button>
      </div>
    </div>
    {message && <p role="status">{message}</p>}
    {error && <p role="alert">{error}</p>}
    <div className="tata-manage">
      <div>
        {!bots.length && <p>还没有领养记录。每个账号最多领养两只，待核验的申请也占用名额。</p>}
        {bots.map(bot => <article className="tata-record" key={bot.id}>
          <div className="tata-row">
            <strong>{bot.name}</strong>
            <span className="tata-badge">{bot.verified ? (bot.public ? '已核验 · 公开' : '已核验 · 不公开') : '待核验 · 未公开'}</span>
          </div>
          <p>机器人 QQ：{bot.user_id}</p>
          {!bot.verified && <>
            <p>申请编号 <CopyButton value={bot.id} /><br /><code>{bot.id}</code></p>
            <p>请用这个机器人 QQ 私下联系管理员核验编号和接入情况。{bot.public ? '核验通过后公开。' : '核验通过后仍不公开。'}</p>
            <a className="tata-text" href={feedback} target="_blank" rel="noopener noreferrer">前往交流群<ArrowUpRight /></a>
          </>}
          <div className="tata-actions">
            <button className="tata-secondary" disabled={busy} onClick={() => { setEditing(bot); setMessage(''); setError('') }}>更新设置</button>
            <button className="tata-text" disabled={busy} onClick={() => save(bot)}>撤回领养</button>
          </div>
        </article>)}
        <p>本站不收取 QQ 密码或 Token。提交申请不会启动机器人；核验后仍需保持自己的客户端在线。</p>
      </div>
      {(editing || bots.length < 2) && <form className="tata-editor" onSubmit={submit} key={editing?.id ?? bots.length}>
        <h2>{editing ? '更新领养设置' : '申请领养'}</h2>
        <label>机器人 QQ 号
          <input name="user_id" inputMode="numeric" required pattern="[1-9][0-9]{4,19}" maxLength={20}
            readOnly={!!editing} defaultValue={editing?.user_id} placeholder="填写自己控制的 QQ 号" />
        </label>
        <label>獭獭昵称
          <input name="name" required minLength={2} maxLength={16} defaultValue={editing?.name} placeholder="2 至 16 个字符" />
        </label>
        <label className="tata-toggle"><input type="checkbox" name="friend" defaultChecked={editing?.auto_accept_friend} />自动通过好友申请</label>
        <label className="tata-toggle"><input type="checkbox" name="invite" defaultChecked={editing?.auto_accept_invite} />自动接受群邀请</label>
        <div>名单可见范围
          <Choice label="名单可见范围" name="visibility" defaultValue={editing?.public ? 'public' : 'private'}
            options={[{ value: 'private', label: '不公开' }, { value: 'public', label: '核验后公开' }]} />
          <p>公开时仅展示昵称、机器人 QQ 号和两项自动接受设置。</p>
        </div>
        {editing && <p>只改可见范围不影响核验。修改昵称或自动接受设置将生成新申请编号，重新核验前不展示在名单中。</p>}
        <div className="tata-actions">
          <button className="tata-primary" disabled={busy} type="submit">{editing ? '保存更新' : '提交申请'}</button>
          {editing && <button className="tata-text" type="button" disabled={busy} onClick={() => setEditing(undefined)}>取消</button>}
        </div>
      </form>}
    </div>
  </>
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
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 8000)
    let active = true
    async function load() {
      try {
        const response = await fetch('/api/tata', { signal: controller.signal, cache: 'no-store' })
        if (!response.ok) throw new Error('Directory unavailable')
        const data = await response.json()
        if (active) setBots(Array.isArray(data) ? data : 'error')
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
          <div><h2>领养一只獭獭</h2><p>在本站申请，用自己的 QQ 号运行 OneBot 客户端。</p></div>
        </div>
        <div className="tata-row">
          {adoptLink}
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
        {bots === 'error' ? '社区名单暂时无法加载，请点击重试。' : keyword ? '没有匹配的社区獭獭。' : '目前没有公开的社区獭獭。'}
        {keyword && <button className="tata-text" onClick={() => update('q', '')}>清空搜索</button>}
      </>}
    </div>}
  </>
}

function Guide({ adopt }: { adopt: boolean }) {
  return <div className="tata-guide">
    <div>
      <h2>{adopt ? '用自己的 QQ 领养獭獭' : '邀请官方獭獭'}</h2>
      {adopt ? <>
        <p>在本站提交申请、更新设置和管理公开范围。只想在群里查游戏资料？直接邀请官方獭獭即可。</p>
        {adoptLink}
      </> : <>
        <p>选择群聊或频道，在 QQ 中确认邀请。如果没有权限，请联系群主或管理员。</p>
        <Invitations />
      </>}
      <div className="tata-actions">
        {!adopt && <a className="tata-text" href="https://bluefissure.github.io/OtterBot/use/" target="_blank" rel="noopener noreferrer"><BookOpen />使用文档<ArrowUpRight /></a>}
        <a className="tata-text" href={feedback} target="_blank" rel="noopener noreferrer"><LifeBuoy />交流与反馈<ArrowUpRight /></a>
      </div>
    </div>
    {adopt ? <ol>
      <li><strong>准备账号和设备</strong><p>准备自己控制的机器人 QQ 号和能保持联网的设备。已有客户端请保留原配置，不要在本站填写密码或 Token。</p></li>
      <li><strong>在「我的领养」提交申请</strong><p>登录本站，填写机器人 QQ 号和昵称，选择好友、群邀请和名单可见范围。每个账号最多两只，默认不公开。</p></li>
      <li><strong>核验归属和接入</strong><p>在交流群联系管理员，用机器人 QQ 私下确认最新申请编号，核对 OneBot 接入和设置。不要在群里发送编号或凭据。提交不等于上线，客户端需自行运行。</p></li>
      <li><strong>更新或撤回</strong><p>回到「我的领养」可查看核验结果、公开或隐藏。修改昵称或自动接受设置需重新核验。撤回会移除本站记录，不会停用客户端。</p></li>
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
      {view === 'manage' ? <Manage /> : view ? <Guide adopt={view === 'adopt'} /> : <Directory query={query} update={update} />}
    </div>
  </section>
}
