import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { BookOpen, Copy, KeyRound, Plus, RefreshCw, ShieldCheck } from 'lucide-react'
import { LoginRequired } from '../components/login-required'
import { Button } from '../components/ui/button'
import { useConfirm } from '../components/ui/confirm'
import { Input, Textarea } from '../components/ui/field'
import { Choice } from '../components/ui/select'
import { toolLabels } from '../mcpTools'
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
const agentLabel = '智能体（MCP协议）'
const applicationTypes = [{ value: 'agent', label: agentLabel }]
const lifetimes = [
  ...[7, 30, 90, 180, 365].map(days => ({ value: String(days), label: `${days} 天` })),
  { value: 'forever', label: '无上限' },
]
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })

// Moving focus must not discard the current application's unsaved key note.
function moveTab(event: KeyboardEvent<HTMLButtonElement>, index: number, count: number) {
  let next: number
  switch (event.key) {
    case 'ArrowUp': next = (index + count - 1) % count; break
    case 'ArrowDown': next = (index + 1) % count; break
    case 'Home': next = 0; break
    case 'End': next = count - 1; break
    default: return
  }
  event.preventDefault()
  event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role=tab]')[next]?.focus()
}

function Secret({ token, close }: { token: string; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [message, setMessage] = useState('')
  useEffect(() => { dialog.current?.showModal() }, [])
  async function copy() {
    try { await navigator.clipboard.writeText(token); setMessage('已复制') }
    catch { setMessage('无法访问剪贴板，请手动复制。') }
  }
  return <dialog className="dev-secret" ref={dialog} onCancel={e => e.preventDefault()}
    aria-labelledby="dev-secret-title" aria-describedby="dev-secret-warning">
    <h3 id="dev-secret-title">保存新密钥</h3>
    <p id="dev-secret-warning">完整密钥仅显示一次。请存入密钥管理器，切勿放入前端代码。</p>
    <code>{token}</code><p role="status">{message}</p>
    <div className="dev-row">
      <Button onClick={copy}><Copy size={16}/>复制密钥</Button>
      <Button variant="primary" onClick={() => { dialog.current?.close(); close() }}>已保存，关闭</Button>
    </div>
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
  const [secret, setSecret] = useState('')
  const secretTrigger = useRef<HTMLButtonElement | null>(null)
  const keysHeading = useRef<HTMLHeadingElement>(null)
  const [confirm, confirmation] = useConfirm()
  const app = data?.apps.find(a => a.id === selected) ?? data?.apps[0]
  const keys = app?.keys.filter(k => !k.revoked_at)

  async function request(path = '', body?: object) {
    const res = await fetch('/api/developer' + path, body ? {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    } : { cache: 'no-store' })
    if (res.status === 401) {
      setData(undefined); setSecret(''); setCreating(false); setNewNote('')
      setSelected(''); setNotice(''); setLogin(true)
      return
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
        if (result === undefined) return
        if (result.token) setSecret(result.token)
        onSuccess?.()
        if (!path) { setSelected(result.id); setCreating(false) }
        setNotice(success)
      }
      const dashboard: Dashboard | undefined = await request()
      if (dashboard === undefined) return
      if (!Array.isArray(dashboard?.tool_names) || !dashboard.tool_names.every(name => typeof name === 'string') ||
          !Array.isArray(dashboard.apps) || !dashboard.apps.every(app => Array.isArray(app?.tools) && Array.isArray(app.keys))) {
        throw new Error('开发者服务与页面版本不一致，请保存密钥和编辑内容，等待升级完成后刷新核对。请勿重复提交。')
      }
      setData(dashboard)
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
  if (login) return <LoginRequired returnTo="/developer/" />
  return <section className="wrap panel developer">
    <div className="dev-row"><h2><BookOpen/>我的应用</h2>
      <Button disabled={busy} onClick={() => run()}><RefreshCw size={16}/>{busy ? '同步中…' : '刷新'}</Button>
      {data && <Button variant={creating ? 'outline' : 'primary'} disabled={busy} onClick={() => setCreating(!creating)}>
        {!creating && <Plus size={16}/>}{creating ? '取消申请' : '申请应用'}</Button>}
    </div>
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
    {!data && <p>通过 MCP 将工具接入智能体。应用审核与工具授权由管理员分别处理。</p>}
    {creating && <form onSubmit={apply}>
      <label>应用名称<Input name="name" required maxLength={128} pattern=".*\S.*"/></label>
      <div>应用类型<Choice label="应用类型" name="client_type"
        defaultValue="agent" options={applicationTypes}/></div>
      <label>外部应用 ID（选填）<Input name="external_app_id" maxLength={160}/></label>
      <label>申请用途<Textarea name="description" rows={3} required maxLength={2000} placeholder="说明使用场景、所需工具和使用范围"/></label>
      <Button type="submit" variant="primary" disabled={busy}>提交审核</Button>
    </form>}
    {data && !app && !creating && <p>尚未申请应用。提交用途和所需工具，审核通过后即可管理 MCP 密钥。</p>}
    {data && app && !creating && <div className="dev-grid">
      <div role="tablist" aria-label="我的应用" aria-orientation="vertical">
        {data.apps.map((a, index) => <Button key={a.id} role="tab" id={`dev-tab-${a.id}`} aria-selected={app.id === a.id}
          aria-controls="dev-app" tabIndex={app.id === a.id ? 0 : -1} disabled={busy}
          onKeyDown={event => moveTab(event, index, data.apps.length)}
          onClick={() => { setSelected(a.id); setNewNote(''); setNotice(''); setError('') }}>
          <span>{a.name}</span><small>{status[a.status]}</small>
        </Button>)}
      </div>
      <article role="tabpanel" id="dev-app" aria-labelledby={`dev-tab-${app.id}`} tabIndex={0}>
        <div className="dev-row"><h3>{app.name}</h3><strong>{status[app.status]}</strong></div>
        <p>{agentLabel} · {app.tier} · {date(app.created_at)} 创建</p>
        <code>ID: {app.id}</code>{app.external_app_id && <p>外部应用 ID：{app.external_app_id}</p>}
        <p>{app.description}</p>
        <h3><ShieldCheck/>工具权限</h3><p>以下是当前应用的授权状态。应用启用后，只能调用已授权的工具。</p>
        <div className="dev-tools">{data.tool_names.map(tool => <div key={tool}>
          <div><b>{toolLabels[tool] ?? tool}</b><small>{tool}</small></div>
          {app.tools.includes(tool) ? <strong>已授权</strong> : <span>未授权</span>}
        </div>)}</div>
        <h3 ref={keysHeading} tabIndex={-1}><KeyRound/>访问密钥</h3>
        {app.status === 'active' ? <div className="dev-row dev-create">
          <div className="dev-row">新密钥有效期<Choice label="新密钥有效期"
            value={ttl} onChange={setTtl} options={lifetimes} disabled={busy}/></div>
          <Input aria-label="新密钥备注" placeholder="密钥备注（选填）" maxLength={128} disabled={busy}
            value={newNote} onChange={e => setNewNote(e.target.value)}/>
          <Button disabled={busy} variant="primary" onClick={event => {
            secretTrigger.current = event.currentTarget
            void run(`/${app.id}/keys`, { ttl_days: ttlDays, note: newNote.trim() || null }, '密钥已创建。', () => setNewNote(''))
          }}>创建密钥</Button>
        </div> : <p>{app.status === 'pending' ? '等待管理员审核后方可创建密钥。' : '该应用的所有密钥均无法调用工具。'}</p>}
        {!keys?.length && <p>暂无密钥</p>}
        {keys?.map(k => <div className="dev-key" key={k.id}>
          <div className="dev-row">
            {k.note && <b className="dev-note">{k.note}</b>}
            <code>{k.prefix}…</code>
            <span>{k.expired ? '已过期' : app.status !== 'active' ? '不可用' : k.expires_at ? '有效' : '永久有效'}</span>
            {!k.expired && <>
              {app.status === 'active' && <Button disabled={busy} onClick={async event => {
                const trigger = event.currentTarget
                if (!await confirm({
                  title: `轮换 ${k.prefix}…？`,
                  description: `新密钥有效期：${ttlDays === null ? '无上限' : `${ttlDays} 天`}，沿用原备注。旧密钥最多保留 1 小时，请及时更新调用方。`,
                  action: '轮换',
                })) return
                secretTrigger.current = trigger
                await run(`/${app.id}/keys/${k.id}/rotate`, { ttl_days: ttlDays }, '密钥已轮换，请在旧密钥过期前更新调用方。')
              }}>轮换</Button>}
              <Button variant="destructive" disabled={busy} onClick={async () => {
                if (await confirm({ title: `立即撤销 ${k.prefix}…？`, description: '此操作无法撤回。', action: '撤销' })) {
                  await run(`/${app.id}/keys/${k.id}/revoke`, {}, '密钥已撤销。')
                }
              }}>撤销</Button>
            </>}
          </div>
          <small>创建 {date(k.created_at)}{k.expires_at && ` · 到期 ${date(k.expires_at)}`} · {k.last_used_at ? `上次使用 ${date(k.last_used_at)}` : '从未使用'}</small>
        </div>)}
        {app.status !== 'disabled' && <Button variant="destructive" disabled={busy} onClick={async () => {
          if (await confirm({ title: `永久停用「${app.name}」？`, description: '所有密钥将失效，无法重新启用。', action: '停用应用' })) {
            await run(`/${app.id}/disable`, {}, '应用已停用。')
          }
        }}>停用应用</Button>}
      </article>
    </div>}
    {confirmation}
    {secret && <Secret token={secret} close={() => {
      setSecret('')
      const trigger = secretTrigger.current
      if (trigger?.isConnected && !trigger.disabled) trigger.focus()
      else keysHeading.current?.focus()
      secretTrigger.current = null
    }}/>}
  </section>
}
