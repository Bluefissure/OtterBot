import { useEffect, useState } from 'react'
import { Fingerprint, KeyRound, LogOut, ShieldCheck, Users } from 'lucide-react'
import { Link, useLocation } from 'react-router'
import { Button } from '../components/ui/button'
import { useConfirm } from '../components/ui/confirm'
import { loginReturn, rememberQQLogin, takeQQLogin } from '../login-return'
import { UpdateButton } from '../pwa'
import './account.css'

type Binding = { kind: string; bound_at: string; key: string }
type Availability = { login_available: boolean }
type Account = { id: string; bindings: Binding[]; expires_at: string; is_admin: boolean }
const errors: Record<string, string> = {
  state: '授权已过期或来自其他浏览器，请重新登录。', cancelled: '未完成 QQ 授权，请重新登录。',
  provider: 'QQ 身份验证失败，请稍后重试。', conflict: '绑定信息已变更，请重新登录。',
}
const api = '/api/account/'

function signalSession(signedIn: boolean) {
  try {
    const value = signedIn ? '1' : '0'
    if (signedIn && localStorage.getItem('otter-signed-in') === value) {
      localStorage.setItem('otter-session-change', crypto.randomUUID())
    }
    localStorage.setItem('otter-signed-in', value)
  } catch { /* Other tabs recheck on focus. */ }
}

export default function AccountPage() {
  const [user, setUser] = useState<Account>()
  const [available, setAvailable] = useState<Availability>()
  const [failure, setFailure] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirm, confirmation] = useConfirm()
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
        signalSession(true)
        if (target && account.bindings.some(binding => binding.kind === 'connect')) {
          location.replace(target)
          return
        }
        setUser(account)
      } else if (result.status === 401) {
        signalSession(false)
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
    if (everywhere && !await confirm({
      title: '退出所有设备？', description: '包括本机在内的所有设备都将退出登录。', action: '退出所有设备',
    })) return
    setBusy(true)
    setFailure('')
    try {
      const response = await fetch(api + (everywhere ? 'logout?everywhere=true' : 'logout'), { method: 'POST' })
      if (response.ok || response.status === 401) {
        signalSession(false)
        location.replace('/account/')
      } else setFailure('退出失败，请刷新页面后重试。')
    } catch { setFailure('网络连接失败，请刷新页面确认操作结果。') }
    finally { setBusy(false) }
  }

  const logins = user?.bindings.filter(b => b.kind === 'connect')

  return <section className="wrap panel acct" aria-label="个人中心">
    {typeof error === 'string' && error && <p role="alert">{error}</p>}
    {failure && <p role="alert">{failure} <Button onClick={() => location.reload()}>刷新页面</Button></p>}
    {user || available !== undefined ? <>
      <div className="acct-banner">
        <Fingerprint size={36}/>
        <div><h2>{user ? '我的账号' : '登录个人中心'}</h2>
          <p>{user ? `本站账号 ID：${user.id}` : '登录后可查看本站账号、管理群聊。'}</p>
        </div>
        {user && <div className="acct-links">
          <Link data-slot="button" to="/account/groups/"><Users size={16}/>群管理</Link>
          {user.is_admin && <Link data-slot="button" to="/admin/"><ShieldCheck size={16}/>管理中心</Link>}
        </div>}
      </div>
      <div className="acct-cols">
        <div>
          <h3><KeyRound/>登录方式</h3>
          {user ? <>
            {logins?.map(b => <div className="acct-row" key={b.key}>
              <div><strong>QQ 互联</strong><p>绑定于 {new Date(b.bound_at).toLocaleString('zh-CN')}</p></div>
              <span>已绑定</span>
            </div>)}
            {!logins?.length && <p>当前账号尚未绑定 QQ 互联。</p>}
          </> : available?.login_available ? <>
              <a data-slot="button" data-variant="primary" href={api + 'login'} onClick={event => {
                if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
                  rememberQQLogin(loginReturn(search))
                }
              }}>使用 QQ 互联登录</a>
          </> : <>
            <p role="status">本站暂未启用登录方式。</p>
            <Button onClick={() => location.reload()}>重新检查登录服务</Button>
          </>}
        </div>
        <div>
          <h3><ShieldCheck/>登录安全</h3>
          {user ? <>
            <p>当前有效至 {new Date(user.expires_at).toLocaleString('zh-CN')}。使用时自动续期，登录满 180 天需重新验证。在公共设备上使用后，请及时退出。</p>
            <div className="acct-actions">
              <Button disabled={busy} onClick={() => logout()}><LogOut size={16}/>退出登录</Button>
              <Button variant="destructive" disabled={busy} onClick={() => logout(true)}>退出所有设备</Button>
            </div>
          </> : <p>登录后 30 天内有效，使用时自动续期，最长 180 天。你可以单独退出当前设备，也可以一次退出所有设备。</p>}
        </div>
      </div>
    </> : !failure && <p role="status">正在读取账号状态…</p>}
    <UpdateButton/>
    {confirmation}
  </section>
}
