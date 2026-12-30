import { createRoot } from 'react-dom/client'
import { BrowserRouter, Link, Navigate, NavLink, Route, Routes, useMatch, useSearchParams } from 'react-router'
import { lazy, Suspense, useEffect, useRef, useState, type ComponentType } from 'react'
import { ArrowUpRight, BookOpen, Coffee, Compass, Map, MessagesSquare, Moon, Sparkles, Sun } from 'lucide-react'
import './style.css'
import { AppStatus, restorePage, UpdateProvider } from './pwa'
import { ClockEntry } from './routes/ClockEntry'
import { IconButton } from './components/ui/button'
import { SearchField } from './components/ui/search-field'
import { ToggleGroup } from './components/ui/toggle-group'

function lazyPage(load: () => Promise<{ default: ComponentType }>) {
  return lazy(async () => {
    const path = location.pathname
    const key = `otter-route-retry:${path}`
    try {
      const page = await load()
      try { sessionStorage.removeItem(key) } catch { /* Storage may be disabled. */ }
      return page
    } catch {
      // Vite rejects the import on preload errors. Never refresh a live form or replay a write.
      function Upgrade() {
        if (!useMatch(path)) return null
        let retried = true
        try { retried = sessionStorage.getItem(key) !== null } catch { /* Manual recovery only. */ }
        function retry() {
          try { sessionStorage.setItem(key, '1') } catch { return }
          location.reload()
        }
        return <section className="wrap panel" role="alert">
          <p>页面资源加载失败，站点可能正在升级。请检查网络，保存好未提交的内容后再刷新。</p>
          {retried ? <p>请稍后手动刷新页面。</p> : <button onClick={retry}>刷新至最新版本</button>}
        </section>
      }
      return { default: Upgrade }
    }
  })
}

const Hunt = lazyPage(() => import('./routes/hunt'))
const Fate = lazyPage(() => import('./routes/fate'))
const pages = [
  { id: 'tata', title: '獭獭列表', label: 'OTTER BOT', Page: lazyPage(() => import('./routes/tata')) },
  { id: 'quest', title: '任务流程', label: 'QUEST MAP', Page: lazyPage(() => import('./routes/quest')) },
  { id: 'hunt', title: '狩猎时钟', label: 'HUNT CLOCK', Page: Hunt },
  { id: 'image', title: '獭之图库', label: 'GALLERY', Page: lazyPage(() => import('./routes/image')) },
  { id: 'links', title: '友情链接', label: 'FRIENDS', Page: Friends },
  { id: 'developer', title: '开发者中心', label: 'DEVELOPERS', Page: lazyPage(() => import('./routes/developer')) },
  { id: 'account', title: '个人中心', label: 'MY ACCOUNT', Page: lazyPage(() => import('./routes/account')) },
  { id: 'fate', title: '特殊 FATE', label: 'SPECIAL FATE', Page: Fate },
]
const groups = { id: 'account', title: '群管理', label: 'MY GROUPS', Page: lazyPage(() => import('./routes/account-groups')) }
const admin = { id: 'developer', title: '管理中心', label: 'ADMIN', Page: lazyPage(() => import('./routes/admin')) }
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
    const bar = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
    if (bar) bar.content = theme === 'dark' ? '#1c2b3c' : '#ffffff'
    setDark(!dark)
    try {
      localStorage.setItem('otter-theme', theme)
    } catch { /* Keep the current theme even without storage. */ }
  }
  return <header><div className="wrap bar">
    <Link className="brand" to="/tata/"><img src="/tata.webp" alt="" />OtterBot<Sparkles size={16} /></Link>
    <nav className="primary" aria-label="主导航">
      {pages.slice(0, 5).map(({ id, title }) => id === 'hunt'
        ? <ClockEntry key={id} title={title}/>
        : <NavLink key={id} to={`/${id}/`}>{title}</NavLink>)}
    </nav>
    <div className="actions">
      <IconButton className="theme" aria-label="深色模式" aria-pressed={dark} title={dark ? '切换浅色模式' : '切换深色模式'} onClick={toggleTheme}>
        {dark ? <Sun size={21} /> : <Moon size={21} />}
      </IconButton>
      <NavLink className="developers" to="/developer/">开发者中心</NavLink>
      <NavLink className="login" data-slot="button" data-variant="primary" to="/account/">个人中心</NavLink>
    </div>
  </div></header>
}

function Friends() {
  const [params, setParams] = useSearchParams()
  const search = useRef<HTMLInputElement>(null)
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
      <div className="friends-tools">
        <ToggleGroup label="站点分类" options={categories} value={category}
          onChange={item => filter('category', item === '全部' ? '' : item)}>{item => item}</ToggleGroup>
        <SearchField label="搜索站点" inputRef={search} placeholder="搜索站点名称或网址"
          value={query} onChange={value => filter('q', value)}/>
      </div>
      <div className="grid">{sites.map(({ name, url, category, icon: Icon, color }) =>
        <a className="site" href={url} key={url} target="_blank" rel="noopener noreferrer">
          <span className={`symbol ${color}`}><Icon /></span>
          <div><strong>{name}</strong><small>{category} · {new URL(url).hostname.replace(/^www\./, '')}</small></div>
          <ArrowUpRight size={18} />
        </a>
      )}</div>
      {!sites.length && <p role="status">没有匹配的站点。<Link to="/links/" onClick={() => search.current?.focus()}>清除筛选</Link></p>}
    </section>
}

function PageLayout({ id, title, label, Page }: typeof pages[number]) {
  const clock = id === 'hunt' || id === 'fate'
  const art = clock ? 'hunt' : id
  const scene = id === 'tata' ? '/limsa.webp' : `/${art}-scene.svg`
  const mascot = id === 'tata' ? '/otter.svg' : id === 'links' ? '/tata.svg' : `/${art}.svg`
  useEffect(() => {
    document.title = `${title} · OtterBot`
    window.scrollTo(0, 0)
  }, [title])
  return <>
    <section className="hero" style={{ backgroundImage: `var(--shade), url(${scene})` }}>
      <div className="wrap">
        <div className="kicker"><Compass size={18} /> {label}</div>
        <h1>{title}</h1>
        <img className="mascot" src={`${mascot}?v=20261224`} alt="" />
      </div>
    </section>
    {!clock && <Suspense fallback={<p role="status">加载中…</p>}><Page /></Suspense>}
  </>
}

function HuntSession() {
  const hunt = useMatch('/hunt/')
  const fate = useMatch('/fate/')
  const active = !!(hunt || fate)
  const [visited, setVisited] = useState(false)
  useEffect(() => { if (active) setVisited(true) }, [active])
  if (!active && !visited) return null
  return <>
    <Suspense fallback={hunt && <p role="status">加载中…</p>}><Hunt /></Suspense>
    <Suspense fallback={fate && <p role="status">加载中…</p>}><Fate /></Suspense>
  </>
}

const resumeRoutes = [...pages.map(({ id }) => `/${id}/`), '/account/groups/', '/admin/']
restorePage(resumeRoutes)

function App() {
  const page = useMatch('/:page')?.params.page
  return <><Header /><AppStatus routes={resumeRoutes} /><main data-page={page}><Routes>
    <Route path="/" element={<Navigate to="/tata/" replace />} />
    {pages.map(page => <Route key={page.id} path={`/${page.id}/`} element={<PageLayout {...page} />} />)}
    <Route path="/account/groups/" element={<PageLayout {...groups} />} />
    <Route path="/admin/" element={<PageLayout {...admin} />} />
    <Route path="*" element={<p>未找到页面。<Link to="/links/">返回友情链接</Link></p>} />
  </Routes><HuntSession /></main></>
}

createRoot(document.getElementById('root')!).render(<UpdateProvider><BrowserRouter><App /></BrowserRouter></UpdateProvider>)
