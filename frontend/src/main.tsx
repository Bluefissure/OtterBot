import { createRoot } from 'react-dom/client'
import { BrowserRouter, Link, Navigate, NavLink, Route, Routes, useSearchParams } from 'react-router'
import { lazy, Suspense, useEffect, useState } from 'react'
import { ArrowUpRight, BookOpen, Coffee, Compass, Map, MessagesSquare, Moon, Search, Sparkles, Sun, X } from 'lucide-react'
import './style.css'

const pages = [
  { id: 'tata', title: '獭獭列表', label: 'OTTER BOT', Page: lazy(() => import('./routes/tata')) },
  { id: 'quest', title: '任务流程', label: 'QUEST MAP', Page: lazy(() => import('./routes/quest')) },
  { id: 'hunt', title: '狩猎时钟', label: 'HUNT CLOCK', Page: lazy(() => import('./routes/hunt')) },
  { id: 'image', title: '獭之图库', label: 'GALLERY', Page: lazy(() => import('./routes/image')) },
  { id: 'links', title: '友情链接', label: 'FRIENDS', Page: Friends },
  { id: 'developer', title: '开发者中心', label: 'DEVELOPERS', Page: lazy(() => import('./routes/developer')) },
  { id: 'account', title: '个人中心', label: 'MY ACCOUNT', Page: lazy(() => import('./routes/account')) },
]
const resources = [
  { name: '灰机 Wiki', url: 'https://ff14.huijiwiki.com/wiki/首页', category: '攻略资料', icon: BookOpen, color: 'teal' },
  { name: 'NGA', url: 'https://bbs.nga.cn/thread.php?fid=-362960', category: '玩家社区', icon: MessagesSquare, color: 'gold' },
  { name: '素素攻略站', url: 'https://www.ffxiv.cn/', category: '攻略资料', icon: Map, color: 'blue' },
  { name: '肥肥咖啡', url: 'https://www.ffcafe.cn/', category: '实用工具', icon: Coffee, color: 'rose' },
]
const categories = ['全部', ...new Set(resources.map(site => site.category))]

function Header() {
  const [dark, setDark] = useState(document.documentElement.dataset.theme === 'dark')
  function toggleTheme() {
    const theme = dark ? 'light' : 'dark'
    document.documentElement.dataset.theme = theme
    setDark(!dark)
    try {
      localStorage.setItem('otter-theme', theme)
    } catch { /* Keep the current theme even without storage. */ }
  }
  return <header><div className="wrap bar">
    <Link className="brand" to="/"><img src="/tata.webp" alt="" />OtterBot<Sparkles size={16} /></Link>
    <nav className="primary" aria-label="主导航">
      {pages.slice(0, 5).map(({ id, title }) => <NavLink key={id} to={`/${id}/`}>{title}</NavLink>)}
    </nav>
    <div className="actions">
      <button className="theme" aria-label="深色模式" aria-pressed={dark} title={dark ? '切换浅色模式' : '切换深色模式'} onClick={toggleTheme}>
        {dark ? <Sun size={21} /> : <Moon size={21} />}
      </button>
      <NavLink className="developers" to="/developer/">开发者中心</NavLink>
      <NavLink className="login" to="/account/">个人中心</NavLink>
    </div>
  </div></header>
}

function Friends() {
  const [params, setParams] = useSearchParams()
  const category = categories.find(item => item === params.get('category')) ?? '全部'
  const query = params.get('q') ?? ''
  const sites = resources.filter(site => (category === '全部' || site.category === category) &&
    `${site.name} ${site.url}`.toLowerCase().includes(query.trim().toLowerCase()))
  function filter(key: string, value: string) {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: true })
  }
  return <section className="wrap panel friends" aria-label="站点目录">
      <div className="tools">
        <div className="filters">{categories.map(item =>
          <button key={item} aria-pressed={category === item} onClick={() => filter('category', item === '全部' ? '' : item)}>{item}</button>
        )}</div>
        <label className="search"><Search size={18} /><input aria-label="搜索站点" placeholder="搜索站点名称或网址" value={query} onChange={e => filter('q', e.target.value)} />
          {query && <button aria-label="清空搜索" onClick={() => filter('q', '')}><X size={16} /></button>}
        </label>
      </div>
      <div className="grid">{sites.map(({ name, url, category, icon: Icon, color }) =>
        <a className="site" href={url} key={url} target="_blank" rel="noopener noreferrer">
          <span className={`symbol ${color}`}><Icon /></span>
          <div><strong>{name}</strong><small>{category} · {new URL(url).hostname.replace(/^www\./, '')}</small></div>
          <ArrowUpRight size={18} />
        </a>
      )}</div>
      {!sites.length && <p role="status">没有匹配的站点。<Link to="/links/">清除筛选</Link></p>}
    </section>
}

function PageLayout({ id, title, label, Page }: typeof pages[number]) {
  const scene = id === 'links' || id === 'tata' ? '/limsa.webp' : `/${id}-scene.svg`
  const mascot = id === 'links' ? '/otter.svg' : `/${id}.svg`
  useEffect(() => {
    document.title = `${title} · OtterBot`
    window.scrollTo(0, 0)
  }, [title])
  return <main className={`page-${id}`}>
    <section className="hero" style={{ backgroundImage: `var(--shade), url(${scene})` }}>
      <div className="wrap">
        <div className="kicker"><Compass size={18} /> {label}</div>
        <h1>{title}</h1>
        <img className="mascot" src={mascot} alt="" />
      </div>
    </section>
    <Suspense fallback={<p role="status">加载中…</p>}><Page /></Suspense>
  </main>
}

function App() {
  return <BrowserRouter><Header /><Routes>
    <Route path="/" element={<Navigate to="/tata/" replace />} />
    {pages.map(page => <Route key={page.id} path={`/${page.id}/`} element={<PageLayout {...page} />} />)}
    <Route path="*" element={<p>未找到页面。<Link to="/links/">返回友情链接</Link></p>} />
  </Routes></BrowserRouter>
}

createRoot(document.getElementById('root')!).render(<App />)
