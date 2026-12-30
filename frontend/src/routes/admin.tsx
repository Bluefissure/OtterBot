import { useEffect, useState } from 'react'
import { ChevronDown, RefreshCw } from 'lucide-react'
import { toolLabels } from '../mcpTools'
import Protection from './adminProtection'
import './admin.css'

const filters = { pending: '待审核', active: '已启用', disabled: '已停用', all: '全部' }
type Filter = keyof typeof filters
type App = {
  id: string; name: string; owner_id: string; description: string; external_app_id: string | null
  created_at: string; approved_at: string | null; status: Exclude<Filter, 'all'>; tools: string[]
}
type List = { apps: App[]; tool_names: string[]; has_more: boolean }
type Usage = { items: { tool: string; status: string; created_at: string; elapsed_ms: number }[]; has_more: boolean }
const base = '/api/admin/apps'
const results: Record<string, string> = { ok: '成功', error: '失败', forbidden: '无权限', limited: '限流' }
const date = (value: string) => new Date(value).toLocaleString('zh-CN')
const label = (tool: string) => toolLabels[tool] ?? tool

type PagerProps = { page: number; more: boolean; go: (page: number) => void }
function Pager({ page, more, go }: PagerProps) {
  if (page === 1 && !more) return null
  return <div className="admin-row admin-pages">
    <button disabled={page === 1} onClick={() => go(page - 1)}>上一页</button>
    第 {page} 页<button disabled={!more} onClick={() => go(page + 1)}>下一页</button>
  </div>
}

function usePage<T>(url: string, deny: (status: number) => void) {
  const [data, setData] = useState<T>()
  const [failed, setFailed] = useState(false)
  const [revision, setRevision] = useState(0)
  function reload() {
    setData(undefined)
    setFailed(false)
    setRevision(n => n + 1)
  }
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    async function load() {
      try {
        const response = await fetch(url, { signal, cache: 'no-store' })
        if (response.status === 401 || response.status === 403) return deny(response.status)
        if (!response.ok) throw new Error()
        const result = await response.json()
        if (!signal.aborted) setData(result)
      } catch {
        if (!signal.aborted) setFailed(true)
      }
    }
    load()
    return () => controller.abort()
  }, [url, revision, deny])
  return { data, reload, failed }
}

function History({ id, deny }: { id: string; deny: (status: number) => void }) {
  const [page, setPage] = useState(1)
  const { data, reload, failed } = usePage<Usage>(`${base}/${id}/usage?page=${page}`, deny)
  return <div className="admin-history">
    {failed ? <p role="alert">调用记录加载失败。<button onClick={reload}>重试</button></p>
      : !data ? <p role="status">正在加载调用记录…</p>
      : <>{data.items.length === 0 ? <p>暂无调用记录。</p> : <table>
        <thead><tr><th>调用时间</th><th>工具</th><th>结果</th><th>耗时</th></tr></thead>
        <tbody>{data.items.map((item, i) => <tr key={i}>
          <td>{date(item.created_at)}</td><td>{label(item.tool)}</td><td>{results[item.status] ?? item.status}</td><td>{item.elapsed_ms} ms</td>
        </tr>)}</tbody>
      </table>}
      <Pager page={page} more={data.has_more} go={n => { setPage(n); reload() }}/></>}
  </div>
}

const actions = { approve: '通过申请', reject: '拒绝申请', disable: '停用应用', permissions: '保存权限' }
type Action = keyof typeof actions
function Review({ app, names, save, deny }: {
  app: App; names: string[]; save: (action: Action, tools: string[]) => void; deny: (status: number) => void
}) {
  const pending = app.status === 'pending'
  const [tools, setTools] = useState<string[]>(pending ? [] : app.tools)
  const [history, setHistory] = useState(false)
  const changed = tools.length !== app.tools.length || tools.some(tool => !app.tools.includes(tool))
  function submit(action: Action) {
    const effect = action === 'reject' ? '拒绝后应用将永久停用。' : action === 'disable'
      ? '所有密钥将失效，无法重新启用。' : `保存后可用工具：${tools.map(label).join('、') || '无'}。`
    if (confirm(`确认${actions[action]}？\n应用：${app.name}\n${effect}`)) save(action, tools)
  }
  return <div className="admin-review">
    <dl>
      <dt>申请用途</dt><dd>{app.description || '未填写'}</dd>
      <dt>申请人 UUID</dt><dd>{app.owner_id}</dd>
      <dt>应用 UUID</dt><dd>{app.id}</dd>
      {app.external_app_id && <><dt>外部应用 ID</dt><dd>{app.external_app_id}</dd></>}
      {app.approved_at && <><dt>通过时间</dt><dd>{date(app.approved_at)}</dd></>}
    </dl>
    {app.status !== 'disabled' && <>
      <h3>工具权限（已选 {tools.length} 项）</h3>
      <div className="admin-grants">{names.map(tool => <label key={tool}>
        <input type="checkbox" checked={tools.includes(tool)} onChange={e => setTools(e.target.checked
          ? [...tools, tool] : tools.filter(t => t !== tool))}/>{label(tool)}
      </label>)}</div>
      <div className="admin-row">
        <button className="admin-primary" disabled={!pending && !changed} onClick={() => submit(pending ? 'approve' : 'permissions')}>
          {pending ? actions.approve : actions.permissions}</button>
        <button className="admin-danger" onClick={() => submit(pending ? 'reject' : 'disable')}>
          {pending ? actions.reject : actions.disable}</button>
      </div>
    </>}
    <button aria-expanded={history} onClick={() => setHistory(!history)}>{history ? '收起' : '查看'}调用记录</button>
    {history && <History id={app.id} deny={deny}/>}
  </div>
}

export default function Admin() {
  const [protect, setProtect] = useState(location.hash === '#protection')
  const [denied, deny] = useState<number>()
  useEffect(() => {
    const navigate = () => setProtect(location.hash === '#protection')
    window.addEventListener('hashchange', navigate)
    return () => window.removeEventListener('hashchange', navigate)
  }, [])
  if (denied) return <section className="wrap panel admin"><p role="alert">{denied === 401
    ? <>请先登录管理员账号。<a href="/account/">前往登录</a></>
    : <>无权访问管理中心。<a href="/account/">返回账户</a></>}</p></section>
  return <section className="wrap panel admin">
    <nav className="admin-row admin-nav" aria-label="管理中心">
      <a href="#apps" aria-current={!protect ? 'page' : undefined}>MCP 应用</a>
      <a href="#protection" aria-current={protect ? 'page' : undefined}>运行保护</a>
    </nav>
    {protect ? <Protection deny={deny}/> : <Applications deny={deny}/>}
  </section>
}

function Applications({ deny }: { deny: (status: number) => void }) {
  const [filter, setFilter] = useState<Filter>('pending')
  const [page, setPage] = useState(1)
  const [selected, select] = useState<string>()
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const query = filter === 'all' ? '' : `status=${filter}&`
  const { data, reload, failed } = usePage<List>(`${base}?${query}page=${page}`, deny)
  function navigate(next: Filter, n: number) {
    setFilter(next); setPage(n); select(undefined); setMessage(''); reload()
  }
  async function save(app: App, action: Action, tools: string[]) {
    const body = action === 'approve' || action === 'permissions' ? { tools, expected_tools: app.tools } : {}
    document.querySelector('.admin-head')?.scrollIntoView({ block: 'nearest' })
    setBusy(true)
    setMessage('正在提交…')
    try {
      const response = await fetch(`${base}/${app.id}/${action}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      })
      if (response.status === 401 || response.status === 403) return deny(response.status)
      if (response.status === 422) return setMessage('未保存，请检查工具权限。')
      if (response.status === 409 || response.status === 404) {
        setMessage('应用状态或权限已变化，未保存。请重新核对。')
      } else if (response.status === 204) {
        setMessage(`${actions[action]}成功。`)
      } else throw new Error()
    } catch {
      setMessage('无法确认操作结果，请核对最新状态后再操作。')
    } finally {
      setBusy(false)
    }
    select(undefined)
    reload()
  }
  return <fieldset disabled={busy}>
      <div className="admin-row admin-head">
        <div className="filters" role="group" aria-label="应用状态">
          {(Object.keys(filters) as Filter[]).map(key => <button key={key} aria-pressed={filter === key}
            onClick={() => navigate(key, 1)}>{filters[key]}</button>)}
        </div>
        <button aria-label="刷新列表" onClick={() => navigate(filter, page)}><RefreshCw size={17}/></button>
      </div>
      {message && <p role="status">{message}</p>}
      {failed ? <p role="alert">应用列表加载失败。<button onClick={reload}>重试</button></p>
        : !data ? <p role="status">正在加载应用…</p>
        : <>{!data.apps.length && <p>暂无{filter === 'all' ? '' : filters[filter]}应用。</p>}
          {data.apps.map(app => <article key={app.id}>
            <button className="admin-summary" aria-expanded={selected === app.id}
              onClick={() => { select(selected === app.id ? undefined : app.id); setMessage('') }}>
              <strong>{app.name}</strong><span>申请于 {date(app.created_at)}</span>
              <b>{filters[app.status]}</b><ChevronDown size={18}/>
            </button>
            {selected === app.id && <Review app={app} names={data.tool_names} deny={deny}
              save={(action, tools) => save(app, action, tools)}/>}
          </article>)}
          <Pager page={page} more={data.has_more} go={n => navigate(filter, n)}/></>}
  </fieldset>
}
