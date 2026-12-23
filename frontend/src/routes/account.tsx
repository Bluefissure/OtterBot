import { useEffect, useState } from 'react'
import { Fingerprint, KeyRound, LogOut, ShieldCheck, Users } from 'lucide-react'
import { Link, useLocation } from 'react-router'
import { loginReturn, rememberQQLogin, takeQQLogin } from '../login-return'
import './account.css'

type Binding = { kind: string; bound_at: string; key: string }
type Availability = { login_available: boolean; email_available: boolean; email_verification_available: boolean }
type Account = Availability & { id: string; bindings: Binding[]; expires_at: string; email: string | null }
const errors: Record<string, string> = {
  state: '授权已过期或来自其他浏览器，请重新登录。', cancelled: '未完成 QQ 授权，请重新登录。',
  provider: 'QQ 身份验证失败，请稍后重试。', conflict: '绑定信息已变更，请重新登录。',
}
const api = '/api/account/'

const modes = { login: '邮箱登录', register: '注册账号', reset: '重设密码', attach: '绑定邮箱', bind: '绑定 QQ 互联', unlink: '解除 QQ 互联' }

function AuthForm({ initial, registration }: { initial: keyof typeof modes; registration?: boolean }) {
  const [mode, setMode] = useState(initial)
  const [sent, setSent] = useState(false)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const qq = mode === 'bind' || mode === 'unlink'
  const verify = mode === 'register' || mode === 'attach'
  const reset = mode === 'reset'
  const tabs = registration ? (['login', 'register', 'reset'] as const) : (['login', 'reset'] as const)

  async function submit(form: HTMLFormElement, send: boolean) {
    const data = Object.fromEntries(new FormData(form))
    const path = qq ? `qq/${mode}` : `email/${send ? 'request' : verify ? 'verify' : mode}`
    setBusy(true)
    setNote('')
    try {
      const res = await fetch(api + path, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(send ? { email: data.email, purpose: mode } : verify ? { ...data, purpose: mode } : data) })
      if (!res.ok) {
        const detail = (await res.json()).detail
        setNote(typeof detail === 'string' ? detail : '请检查邮箱、密码和验证码。')
      } else if (send) {
        setSent(true)
        setNote('如该邮箱可用于此操作，你将收到 16 位验证码，10 分钟内有效。')
      } else if (mode === 'bind') {
        location.assign((await res.json()).url)
      } else if (mode === 'register' || reset) {
        form.reset()
        setMode('login')
        setNote(reset ? '密码已重设，所有设备已退出。请使用新密码登录。' : '邮箱已验证，请使用新密码登录。')
      } else {
        const target = mode === 'login' ? loginReturn(location.search) : null
        location.replace(target ?? '/account/')
      }
    } catch { setNote('请求失败，请稍后重试。') }
    finally { setBusy(false) }
  }

  return <form className="acct-form" onSubmit={event => {
    event.preventDefault()
    void submit(event.currentTarget, verify && !sent)
  }}>
    {initial === 'login' && <div className="acct-tabs">{tabs.map(item =>
      <button key={item} type="button" disabled={busy} aria-pressed={mode === item} onClick={() => {
        setMode(item); setSent(false); setNote('')
      }}>{item === 'reset' ? '忘记密码' : modes[item]}</button>)}</div>}
    {mode === 'attach' && <p>请在 QQ 登录后 15 分钟内绑定邮箱。绑定后需重新登录。</p>}
    {reset && <div className="acct-review">
      <strong>人工审核重置密码</strong>
      <p>请在交流群私聊管理员，核实账号归属后领取一次性重置码。不要在群里公开邮箱或重置码，管理员不会索要密码。</p>
      <p>重置码 10 分钟内有效，输错 5 次即失效。重设成功后所有设备都会退出。</p>
    </div>}
    {mode === 'login' && !registration && <p>仅限已有邮箱账号登录，暂不开放邮箱注册。</p>}
    {qq ? <p>输入本站密码确认{modes[mode]}。{mode === 'unlink' && '解除后会退出其他设备。'}</p> :
      <label>邮箱<input type="email" name="email" autoComplete="username" maxLength={254} required
        onChange={() => { setSent(false); setNote('') }}/></label>}
    {(reset || (verify && sent)) && <label>{reset ? '管理员签发的重置码' : '邮箱验证码'}
      <input key={mode} name="code" autoComplete="one-time-code" required pattern="[0-9a-fA-F]{16}" maxLength={16}
        placeholder={reset ? '16 位重置码' : '16 位验证码'}/></label>}
    {(!verify || sent) && <label>{verify || reset ? '设置新密码（12–128 位）' : '本站密码'}
      <input key={mode} type="password" name="password" required minLength={verify || reset ? 12 : 1} maxLength={128}
        autoComplete={verify || reset ? 'new-password' : 'current-password'}/></label>}
    {note && <p role="status">{note}</p>}
    <button className="acct-primary" disabled={busy}>{verify && !sent ? '发送验证码' : modes[mode]}</button>
    {verify && sent && <button type="button" disabled={busy} onClick={event => void submit(event.currentTarget.form!, true)}>重新发送验证码</button>}
  </form>
}

export default function AccountPage() {
  const [user, setUser] = useState<Account>()
  const [available, setAvailable] = useState<Availability>()
  const [failure, setFailure] = useState('')
  const [busy, setBusy] = useState(false)
  const { search } = useLocation()
  const error = errors[new URLSearchParams(search).get('error') ?? '']

  useEffect(() => {
    const controller = new AbortController()
    const options = { signal: controller.signal }
    async function load() {
      const result = await fetch(api + 'me', options)
      if (controller.signal.aborted) return
      const target = takeQQLogin()
      if (result.ok) {
        const account: Account = await result.json()
        if (controller.signal.aborted) return
        if (target && account.bindings.some(binding => binding.kind === 'connect')) {
          location.replace(target)
          return
        }
        setUser(account)
      } else if (result.status === 401) {
        const status = await fetch(api + 'status', options)
        if (!status.ok) throw new Error()
        setAvailable(await status.json())
      } else throw new Error()
    }
    load().catch(() => {
      if (!controller.signal.aborted) {
        rememberQQLogin(null)
        setFailure('无法读取账号状态，请检查网络或稍后重试。')
      }
    })
    function restored(event: PageTransitionEvent) {
      if (event.persisted) rememberQQLogin(null)
    }
    window.addEventListener('pageshow', restored)
    return () => {
      controller.abort()
      window.removeEventListener('pageshow', restored)
    }
  }, [])

  async function logout(everywhere = false) {
    if (everywhere && !confirm('退出所有设备的登录，包括本机？')) return
    setBusy(true)
    setFailure('')
    try {
      const response = await fetch(api + (everywhere ? 'logout?everywhere=true' : 'logout'), { method: 'POST' })
      if (response.ok || response.status === 401) location.replace('/account/')
      else setFailure('退出失败，请刷新页面后重试。')
    } catch { setFailure('网络连接失败，请刷新页面确认操作结果。') }
    finally { setBusy(false) }
  }

  const logins = user?.bindings.filter(b => b.kind === 'connect')

  return <section className="wrap panel acct" aria-label="个人中心">
    {typeof error === 'string' && error && <p role="alert">{error}</p>}
    {failure && <p role="alert">{failure} <button onClick={() => location.reload()}>刷新页面</button></p>}
    {user || available !== undefined ? <>
      <div className="acct-banner">
        <Fingerprint size={36}/>
        <div><h2>{user ? '我的账号' : '登录个人中心'}</h2>
          <p>{user ? `本站账号 ID：${user.id}` : '登录后可查看本站账号、管理登录方式和群聊。'}</p>
        </div>
        {user && <Link className="acct-primary acct-groups-link" to="/account/groups/"><Users size={18}/>群管理</Link>}
      </div>
      <div className="acct-cols">
        <div>
          <h3><KeyRound/>登录方式</h3>
          {user ? <>
            {logins?.map(b => <div className="acct-row" key={b.key}>
              <div><strong>QQ 互联</strong><p>绑定于 {new Date(b.bound_at).toLocaleString('zh-CN')}</p></div>
              <span>已绑定</span>
            </div>)}
            {user.email && <div className="acct-row"><strong>{user.email}</strong><span>邮箱已验证</span></div>}
            {user.email && user.login_available && <AuthForm initial={logins?.length ? 'unlink' : 'bind'}/>}
            {!user.email && (user.email_verification_available ? <AuthForm initial="attach"/> :
              <p>暂不开放邮箱绑定。请保留当前登录方式。</p>)}
          </> : available?.email_available || available?.login_available ? <>
            {available.login_available && <>
              <p id="qq-login-notice">首次使用 QQ 登录会创建独立账号。已有邮箱账号？请先用邮箱登录，再绑定 QQ 互联。</p>
              <a href={api + 'login'} aria-describedby="qq-login-notice" onClick={event => {
                if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
                  rememberQQLogin(loginReturn(search))
                }
              }}>使用 QQ 互联登录</a>
            </>}
            {available.email_available && <AuthForm initial="login" registration={available.email_verification_available}/>}
          </> : <>
            <p role="status">本站暂未启用登录方式。</p>
            <button className="acct-primary" onClick={() => location.reload()}>重新检查登录服务</button>
          </>}
        </div>
        <div>
          <h3><ShieldCheck/>登录安全</h3>
          {user ? <>
            <p>本次登录有效至 {new Date(user.expires_at).toLocaleString('zh-CN')}。在公共设备上使用后，请及时退出。</p>
            <div className="acct-actions"><button disabled={busy} onClick={() => logout()}><LogOut size={17}/>退出登录</button>
              <button disabled={busy} onClick={() => logout(true)}>退出所有设备</button></div>
          </> : <p>登录有效期为 7 天。你可以单独退出当前设备，也可以一次退出所有设备。</p>}
        </div>
      </div>
    </> : !failure && <p role="status">正在读取账号状态…</p>}
  </section>
}
