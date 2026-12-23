import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { Camera, CodeXml, LogIn, Shell, Telescope, Users } from 'lucide-react'
import './login-required.css'

const pages = {
  '/image/': { icon: Camera, title: '登录后浏览獭之图库' },
  '/hunt/': { icon: Telescope, title: '登录后查看狩猎时钟' },
  '/developer/': { icon: CodeXml, title: '登录后管理开发者应用' },
  '/account/groups/': { icon: Users, title: '登录后管理我的群聊' },
  '/tata/?view=manage': { icon: Shell, title: '登录后管理獭獭领养' },
}

export function LoginRequired({ returnTo }: { returnTo: keyof typeof pages }) {
  const { icon: Icon, title } = pages[returnTo]
  const [status, setStatus] = useState<'loading' | 'available' | 'disabled' | 'error'>('loading')
  useEffect(() => {
    if (status !== 'loading') return
    const controller = new AbortController()
    async function check() {
      const response = await fetch('/api/account/status', { cache: 'no-store', signal: controller.signal })
      if (!response.ok) throw new Error()
      const data = await response.json()
      if (controller.signal.aborted) return
      if (data?.email_available === true || data?.login_available === true) setStatus('available')
      else if (data?.email_available === false && data?.login_available === false) setStatus('disabled')
      else setStatus('error')
    }
    check().catch(() => { if (!controller.signal.aborted) setStatus('error') })
    return () => controller.abort()
  }, [status])

  const prompt = <div className="login-required" role="status">
    <Icon size={44} aria-hidden="true" />
    <h2>{title}</h2>
    {status === 'loading' && <p>正在检查登录方式…</p>}
    {status === 'available' && <Link to={`/account/?returnTo=${encodeURIComponent(returnTo)}`}>
      <LogIn size={17} aria-hidden="true" />前往登录
    </Link>}
    {status === 'disabled' && <p>本站暂未开放登录。</p>}
    {status === 'error' && <p>无法检查登录方式。<button onClick={() => setStatus('loading')}>重试</button></p>}
  </div>
  return returnTo === '/tata/?view=manage' ? prompt : <section className="wrap panel">{prompt}</section>
}
