import { createRoot } from 'react-dom/client'
import { BrowserRouter, Link, Navigate, NavLink, Route, Routes, useSearchParams } from 'react-router'
import { ArrowUpRight, BookOpen, Coffee, Compass, Map, MessagesSquare, Search, Ship, Sparkles, X } from 'lucide-react'
import './style.css'

const legacy = 'https://xn--v9x.net'
const pages = [
  ['獭獭列表', '/tata/'], ['任务流程', '/quest/'], ['狩猎时钟', '/hunt/sonar/'], ['獭之图库', '/image/'],
]
const resources = [
  { name: '灰机 Wiki', url: 'https://ff14.huijiwiki.com/wiki/首页', category: '攻略资料', icon: BookOpen, color: 'teal' },
  { name: 'NGA', url: 'https://bbs.nga.cn/thread.php?fid=-362960', category: '玩家社区', icon: MessagesSquare, color: 'gold' },
  { name: '素素攻略站', url: 'https://www.ffxiv.cn/', category: '攻略资料', icon: Map, color: 'blue' },
  { name: '肥肥咖啡', url: 'https://www.ffcafe.cn/', category: '实用工具', icon: Coffee, color: 'rose' },
  { name: '飞艇坪', url: 'https://www.ffxiv.co/', category: '实用工具', icon: Ship, color: 'violet' },
]
const categories = ['全部', ...new Set(resources.map(site => site.category))]

function Header() {
  return <header><div className="wrap bar">
    <Link className="brand" to="/"><img src="/tata.webp" alt="" />OtterBot<Sparkles size={16} /></Link>
    <nav aria-label="主导航">
      {pages.map(([name, path]) => <a key={path} href={legacy + path}>{name}</a>)}
      <NavLink to="/links/">友情链接</NavLink>
    </nav>
    <a className="login" href={`${legacy}/login/`}>登录旧站</a>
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
  return <main>
    <section className="hero"><div className="wrap">
      <div className="kicker"><Compass size={18} /> FRIENDS</div>
      <h1>友情链接</h1>
      <img className="mascot" src="/tata.webp" alt="" />
    </div></section>
    <section className="wrap panel" aria-label="站点目录">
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
  </main>
}

function App() {
  return <BrowserRouter><Header /><Routes>
    <Route path="/" element={<Navigate to="/links/" replace />} />
    <Route path="/links/" element={<Friends />} />
    <Route path="*" element={<p>未找到页面。<Link to="/links/">返回友情链接</Link></p>} />
  </Routes></BrowserRouter>
}

createRoot(document.getElementById('root')!).render(<App />)
