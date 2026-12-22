import { useEffect, useState } from 'react'
import { BadgeCheck, Fingerprint, KeyRound, LogOut, MailOpen, ShieldCheck } from 'lucide-react'
import './account.css'

const names = { connect: 'QQ 互联', private_bot: '机器人私聊', group_member: '群成员', union: '统一身份' }
type Binding = { kind: keyof typeof names; issuer: string; bound_at: string; key: string }
type Account = { id: string; bindings: Binding[]; expires_at: string }
const errors: Record<string, string> = {
  state: '授权已过期或来自其他浏览器，请重新登录。', cancelled: '未完成 QQ 授权，请重新登录。',
  provider: 'QQ 身份验证失败，请稍后重试。', conflict: '绑定信息已变更，请重新登录。',
}
const api = '/api/account/'

export default function AccountPage() {
  const [user, setUser] = useState<Account>()
  const [available, setAvailable] = useState<boolean>()
  const [failure, setFailure] = useState('')
  const [busy, setBusy] = useState(false)
  const error = errors[new URLSearchParams(location.search).get('error') ?? '']

  useEffect(() => {
    const controller = new AbortController()
    const options = { signal: controller.signal }
    async function load() {
      const result = await fetch(api + 'me', options)
      if (result.ok) setUser(await result.json())
      else if (result.status === 401) {
        const status = await fetch(api + 'status', options)
        if (!status.ok) throw new Error()
        setAvailable((await status.json()).login_available === true)
      } else throw new Error()
    }
    load().catch(() => { if (!controller.signal.aborted) setFailure('无法读取账号状态，请检查网络或稍后重试。') })
    return () => controller.abort()
  }, [])

  async function change(action: string, binding?: Binding) {
    if (binding && !confirm(`解除「${names[binding.kind]} · ${binding.issuer}」绑定？对应服务将无法再通过这条绑定识别你。`)) return
    if (action.includes('?') && !confirm('退出所有设备的登录，包括本机？')) return
    setBusy(true)
    setFailure('')
    try {
      const response = await fetch(api + action, { method: 'POST', ...(binding && {
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(binding),
      }) })
      if (response.ok || response.status === 401) location.replace('/account/')
      else setFailure(response.status === 409 ? '绑定已变更，请刷新后重试。' : '操作失败，请刷新页面后重试。')
    } catch { setFailure('网络连接失败，请刷新页面确认操作结果。') }
    finally { setBusy(false) }
  }

  return <section className="wrap panel acct" aria-label="个人中心">
    {typeof error === 'string' && error && <p role="alert">{error}</p>}
    {failure && <p role="alert">{failure} <button onClick={() => location.reload()}>刷新页面</button></p>}
    {user ? <>
      <div className="acct-banner"><Fingerprint size={36}/><div><h2>我的账号</h2><p>{user.id}</p></div></div>
      <div className="acct-cols">
        <div><h3><BadgeCheck/>身份绑定</h3>
          {user.bindings.map(b => <div className="acct-row" key={`${b.kind}:${b.issuer}`}>
            <div><strong>{names[b.kind]}</strong><p>签发范围：{b.issuer}<br/>绑定于 {new Date(b.bound_at).toLocaleString('zh-CN')}</p></div>
            {b.kind === 'connect' ? <span>登录凭证</span> : <button disabled={busy} onClick={() => change('unlink', b)}>解除绑定</button>}
          </div>)}
          <p>QQ 互联用于登录，不能在此解除。机器人身份仅在平台验证后关联，不接受手动填写的 QQ 号。</p>
        </div>
        <div><h3><ShieldCheck/>登录安全</h3><p>本次登录有效至 {new Date(user.expires_at).toLocaleString('zh-CN')}。在公共设备上使用后，请及时退出。</p>
          <div className="acct-actions"><button disabled={busy} onClick={() => change('logout')}><LogOut size={17}/>退出登录</button>
          <button disabled={busy} onClick={() => change('logout?everywhere=true')}>退出所有设备</button></div>
        </div>
      </div>
    </> : available !== undefined ? <div className="acct-cols">
      <div className="acct-banner"><MailOpen size={40}/><div><h2>欢迎来到小獭的信箱</h2>
        <p>{available ? '登录后，在这里管理身份绑定与登录设备。' : '本站尚未配置 QQ 互联，暂时无法登录。'}</p>
        {available ? <a href={api + 'login'}><KeyRound size={18}/>使用 QQ 登录</a> : <button onClick={() => location.reload()}>重新检查登录服务</button>}
      </div></div>
      <div><h3><ShieldCheck/>授权与隐私</h3><p>首次授权后将创建独立账号。本站只用 QQ 互联返回的应用内标识确认身份，不采集 QQ 号码，也不需要你的 QQ 密码。</p><p>登录有效期为 7 天，可随时退出所有设备。</p></div>
    </div> : !failure && <p role="status">正在读取账号状态…</p>}
  </section>
}
