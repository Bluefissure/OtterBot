import { useEffect, useRef, useState, type FormEvent } from 'react'
import { BookOpen, Copy, KeyRound, Plus, RefreshCw, ShieldCheck } from 'lucide-react'
import { Link } from 'react-router'
import { Choice } from '../components/ui/select'
import './developer.css'

type Key = {
  id: string; prefix: string; note: string | null; expired: boolean; created_at: string
  expires_at: string | null; last_used_at: string | null; revoked_at: string | null
}
type App = {
  id: string; name: string; description: string; status: 'pending' | 'active' | 'disabled'
  client_type: 'agent' | 'third_party' | 'official'; external_app_id: string | null; tier: string
  created_at: string; keys: Key[]; tools: string[]
}
type Dashboard = { apps: App[]; tool_names: string[] }
const status = { pending: '待审核', active: '已启用', disabled: '已停用' }
const types = { agent: '智能体', third_party: '第三方应用', official: '官方应用' }
const applicationTypes = [
  { value: 'third_party', label: types.third_party },
  { value: 'agent', label: types.agent },
]
const lifetimes = [
  ...[7, 30, 90, 180, 365].map(days => ({ value: String(days), label: `${days} 天` })),
  { value: 'forever', label: '无上限' },
]
const labels: Record<string, string> = {
  hunt_history: '狩猎记录', world_search: '服务器查询', weather_forecast: '天气预报', fishing_windows: '钓鱼窗口',
  ocean_fishing: '海钓', item_search: '物品搜索', market_price: '市场价格',
}
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })

function Secret({ token, close }: { token: string; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [message, setMessage] = useState('')
  useEffect(() => { dialog.current?.showModal() }, [])
  async function copy() {
    try { await navigator.clipboard.writeText(token); setMessage('已复制') }
    catch { setMessage('无法访问剪贴板，请手动复制。') }
  }
  return <dialog ref={dialog} onClose={close} onCancel={e => e.preventDefault()}>
    <h3>保存新密钥</h3><p>完整密钥仅显示一次。请存入密钥管理器，切勿放入前端代码。</p>
    <code>{token}</code><p role="status">{message}</p>
    <div className="dev-row"><button onClick={copy}><Copy size={16}/>复制密钥</button>
      <button className="dev-primary" onClick={close}>已保存，关闭</button></div>
  </dialog>
}

export default function Developer() {
  const [data, setData] = useState<Dashboard>()
  const [login, setLogin] = useState(false)
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [selected, setSelected] = useState('')
  const [creating, setCreating] = useState(false)
  const [ttl, setTtl] = useState('90')
  const ttlDays = ttl === 'forever' ? null : Number(ttl)
  const [newNote, setNewNote] = useState('')
  const [editing, setEditing] = useState<{ id: string; note: string }>()
  const [secret, setSecret] = useState('')
  const app = data?.apps.find(a => a.id === selected) ?? data?.apps[0]

  async function request(path = '', body?: object) {
    const res = await fetch('/api/developer' + path, body ? {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    } : { cache: 'no-store' })
    if (res.status === 401) {
      setData(undefined); setSecret(''); setCreating(false); setNewNote(''); setEditing(undefined)
      const auth = await fetch('/api/account/status', { cache: 'no-store' })
      const status = auth.ok ? await auth.json() : null
      const available = status?.email_available === true || status?.login_available === true
      setLogin(available)
      if (!available) throw new Error('账号登录服务暂未开放，请稍后刷新。')
      throw new Error('请先登录后再管理应用。')
    }
    if (res.status === 403) throw new Error('当前站点没有操作权限，请从正式站点重新登录。')
    if (res.status === 422) throw new Error('请检查输入内容，名称和用途不能只包含空格，密钥备注最多 128 个字符。')
    if (!res.headers.get('content-type')?.includes('application/json')) throw new Error('开发者服务暂不可用，请稍后刷新。')
    const result = await res.json()
    if (!res.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '开发者服务暂不可用。')
    return result
  }
  async function run(path = '', body?: object, success = '', onSuccess?: () => void) {
    setBusy(true); setError(''); setNotice('')
    try {
      if (body) {
        const result = await request(path, body)
        if (result.token) setSecret(result.token)
        onSuccess?.()
        if (!path) { setSelected(result.id); setCreating(false) }
        setNotice(success)
      }
      const dashboard: Dashboard = await request()
      if (!Array.isArray(dashboard?.tool_names) || !dashboard.tool_names.every(name => typeof name === 'string') ||
          !Array.isArray(dashboard.apps) || !dashboard.apps.every(app => Array.isArray(app?.tools) && Array.isArray(app.keys))) {
        throw new Error('开发者服务与页面版本不一致，请保存密钥和编辑内容，等待升级完成后刷新核对。请勿重复提交。')
      }
      setData(dashboard); setLogin(false)
    } catch (e) {
      setError(e instanceof Error && !(e instanceof TypeError) ? e.message : '连接失败，请刷新核对当前状态后再操作。')
    } finally { setBusy(false) }
  }
  useEffect(() => { void run() }, [])
  function apply(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const fields = Object.fromEntries(new FormData(e.currentTarget))
    void run('', { ...fields, external_app_id: String(fields.external_app_id).trim() || null }, '申请已提交，审核通过后可创建密钥。')
  }
  return <section className="wrap panel developer">
    <div className="dev-row"><h2><BookOpen/>我的应用</h2>
      <button disabled={busy} onClick={() => run()}><RefreshCw size={16}/>{busy ? '同步中…' : '刷新'}</button>
      {data && <button className="dev-primary" disabled={busy} onClick={() => setCreating(!creating)}>
        {!creating && <Plus size={17}/>}{creating ? '取消申请' : '申请应用'}</button>}
    </div>
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
    {login && <Link className="dev-primary" to="/account/">前往个人中心登录</Link>}
    {!data && <p>通过 MCP 将工具接入第三方应用或智能体。应用审核与工具授权由管理员分别处理。</p>}
    {creating && <form onSubmit={apply}>
      <label>应用名称<input name="name" required maxLength={128} pattern=".*\S.*"/></label>
      <div>应用类型<Choice label="应用类型" name="client_type"
        defaultValue="third_party" options={applicationTypes}/></div>
      <label>外部应用 ID（选填）<input name="external_app_id" maxLength={160}/></label>
      <label>申请用途<textarea name="description" rows={3} required maxLength={2000} placeholder="说明使用场景、所需工具和使用范围"/></label>
      <button className="dev-primary" disabled={busy}>提交审核</button>
    </form>}
    {data && !app && !creating && <p>尚未申请应用。提交用途和所需工具，审核通过后即可管理 MCP 密钥。</p>}
    {data && app && !creating && <div className="dev-grid">
      <aside>{data.apps.map(a => <button key={a.id} aria-pressed={app.id === a.id} disabled={busy}
        onClick={() => { setSelected(a.id); setNewNote(''); setEditing(undefined); setNotice(''); setError('') }}>{a.name}<small>{status[a.status]}</small></button>)}</aside>
      <article>
        <div className="dev-row"><h3>{app.name}</h3><strong>{status[app.status]}</strong></div>
        <p>{types[app.client_type]} · {app.tier} · {date(app.created_at)} 创建</p>
        <code>ID: {app.id}</code>{app.external_app_id && <p>外部应用 ID：{app.external_app_id}</p>}
        <p>{app.description}</p>
        <h3><ShieldCheck/>工具权限</h3><p>以下是当前应用的授权状态。应用启用后，只能调用已授权的工具。</p>
        <div className="dev-tools">{data.tool_names.map(tool => <div key={tool}>
          <b>{labels[tool] ?? tool}</b> · {app.tools.includes(tool) ? <strong>已授权</strong> : '未授权'}<small>{tool}</small>
        </div>)}</div>
        <h3><KeyRound/>访问密钥</h3>
        {app.status === 'active' ? <div className="dev-row">
          <div className="dev-row">新密钥有效期<Choice label="新密钥有效期"
            value={ttl} onChange={setTtl} options={lifetimes} disabled={busy}/></div>
          <input aria-label="新密钥备注" placeholder="密钥备注（选填）" maxLength={128} disabled={busy}
            value={newNote} onChange={e => setNewNote(e.target.value)}/>
          <button disabled={busy} className="dev-primary" onClick={() => run(`/${app.id}/keys`,
            { ttl_days: ttlDays, note: newNote.trim() || null }, '密钥已创建。', () => setNewNote(''))}>创建密钥</button>
        </div> : <p>{app.status === 'pending' ? '等待管理员审核后方可创建密钥。' : '该应用的所有密钥均无法调用工具。'}</p>}
        {!app.keys.length && <p>暂无密钥</p>}
        {app.keys.map(k => <div className="dev-key" key={k.id}>
          <div className="dev-row"><b>{k.prefix}…</b>{k.revoked_at ? '已撤销' : k.expired ? '已过期' : app.status === 'active' ? '有效' : '不可用'}
            {!k.revoked_at && !k.expired && <>
              {app.status === 'active' && <button disabled={busy} onClick={() => confirm(`轮换 ${k.prefix}…？新密钥有效期：${ttlDays === null ? '无上限' : `${ttlDays} 天`}，沿用原备注。旧密钥最多保留 1 小时，请及时更新调用方。`) && run(`/${app.id}/keys/${k.id}/rotate`, { ttl_days: ttlDays }, '密钥已轮换，请在旧密钥过期前更新调用方。')}>轮换</button>}
              <button className="dev-danger" disabled={busy} onClick={() => confirm(`立即撤销 ${k.prefix}…？此操作无法撤回。`) && run(`/${app.id}/keys/${k.id}/revoke`, {}, '密钥已撤销。')}>撤销</button>
            </>}
          </div>
          <div className="dev-row dev-note">
            {editing?.id === k.id ? <>
              <input aria-label={`${k.prefix} 的备注`} placeholder="留空可清除备注" maxLength={128} disabled={busy}
                value={editing.note} onChange={e => setEditing({ id: k.id, note: e.target.value })}/>
              <button disabled={busy} onClick={() => run(`/${app.id}/keys/${k.id}/note`,
                { note: editing.note.trim() || null }, '备注已保存。', () => setEditing(undefined))}>保存</button>
              <button disabled={busy} onClick={() => setEditing(undefined)}>取消</button>
            </> : <>
              {k.note && <span>{k.note}</span>}
              <button disabled={busy} onClick={() => setEditing({ id: k.id, note: k.note ?? '' })}>{k.note ? '编辑备注' : '添加备注'}</button>
            </>}
          </div>
          <small>创建 {date(k.created_at)} · {k.expires_at === null ? '有效期无上限' : `到期 ${date(k.expires_at)}`} · {k.last_used_at ? `上次使用 ${date(k.last_used_at)}` : '从未使用'}</small>
        </div>)}
        {app.status !== 'disabled' && <button className="dev-danger" disabled={busy} onClick={() => confirm(`永久停用「${app.name}」？所有密钥将失效，无法重新启用。`) && run(`/${app.id}/disable`, {}, '应用已停用。')}>停用应用</button>}
      </article>
    </div>}
    {secret && <Secret token={secret} close={() => setSecret('')}/>}
  </section>
}
