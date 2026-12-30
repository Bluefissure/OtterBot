import { Fragment, useEffect, useState } from 'react'

const endpoint = '/api/admin/protection'
const controls = { all: '全部推送', qq: 'QQ 群', web: 'Web Push', hunt: '狩猎', fate: '特殊 FATE' }
const names = { ...controls, test: '测试推送', apple: 'Apple', google: 'Google', mozilla: 'Mozilla' }
const categories = { query: '查询', group: '群管理', write: '写入', search: '公开搜索', detail: '详情', sse: '实时连接', admin: '运行保护' }
type Control = keyof typeof controls
type Counts = { requests: number; exceeded: number; blocked: number }
type Snapshot = {
  traffic: Counts & {
    mode: 'observe' | 'enforce'; connections: number; categories: Record<keyof typeof categories, Counts>
    cooldown_count: number
    cooldowns: { id: string; category: keyof typeof categories; remaining_seconds: number }[]
    releases: { id: string; category: keyof typeof categories; actor: string; at: string }[]
  }
  queue: { pending: number; oldest_seconds: number; expired: number; in_flight: number; in_flight_seconds: number }
  guard: {
    scopes: { scope: keyof typeof names; paused: boolean; rate: number; cooldown_seconds: number;
      sent: number; failed: number; expired: number; blocked: number }[]
    audit: { actor: string; scope: Control; paused: boolean; at: string }[]
  }
}

export default function Protection({ deny }: { deny: (status: number) => void }) {
  const [data, setData] = useState<Snapshot>()
  const [updated, setUpdated] = useState('')
  const [failed, setFailed] = useState(false)
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [revision, refresh] = useState(0)
  useEffect(() => {
    if (busy) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    async function load() {
      try {
        if (document.hidden) return
        const response = await fetch(endpoint, { signal, cache: 'no-store' })
        if (response.status === 401 || response.status === 403) return deny(response.status)
        if (!response.ok) throw new Error()
        const snapshot = await response.json()
        if (signal.aborted) return
        setData(snapshot)
        setUpdated(new Date().toLocaleTimeString('zh-CN'))
        setFailed(false)
      } catch {
        if (!signal.aborted) setFailed(true)
      } finally {
        if (!signal.aborted) timer = window.setTimeout(load, 15000)
      }
    }
    load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [deny, revision, busy])

  async function change(body: { scope: Control; paused: boolean } | { id: string }, action: string, effect: string) {
    if (!confirm(`确认${action}？\n${effect}\n本次操作将记入审计。`)) return
    setBusy(true)
    setMessage('正在提交…')
    try {
      const response = await fetch('id' in body ? `${endpoint}/release` : endpoint, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      })
      if (response.status === 409) return setMessage('冷却已结束，请核对最新状态。')
      if (response.status === 401 || response.status === 403) return deny(response.status)
      if (response.status !== 204) throw new Error()
      setMessage(`已${action}。`)
    } catch {
      setMessage('无法确认操作结果，请核对最新状态。')
    } finally {
      setData(undefined)
      setBusy(false)
    }
  }

  const { guard, traffic, queue } = data ?? {}
  return <div className="admin-protection">
    <div className="admin-row">
      <small>{updated && `更新于 ${updated} · `}每 15 秒刷新</small>
      <button disabled={busy} onClick={() => refresh(n => n + 1)}>刷新状态</button>
    </div>
    {message && <p role="status">{message}</p>}
    {failed && <p role="alert">状态更新失败，请刷新后再操作。</p>}
    {guard && traffic && queue ? <>
      <h3>推送紧急开关</h3>
      <p>任一适用开关暂停即停止服务端推送，不影响前台 SSE 连接和本地提醒。</p>
      <fieldset className="admin-controls" disabled={failed || busy}>
        {(Object.keys(controls) as Control[]).map(scope => {
          const row = guard.scopes.find(item => item.scope === scope)
          if (!row) return null
          const action = row.paused ? '恢复' : '暂停'
          return <Fragment key={scope}>
            <span>{controls[scope]}</span>{row.paused ? <strong>已暂停</strong> : <span>放行</span>}
            <button className={row.paused ? 'admin-primary' : 'admin-danger'} aria-label={action + controls[scope]}
              onClick={() => change({ scope, paused: !row.paused }, action + controls[scope],
                row.paused ? '不补发暂停期间的消息，其他暂停和限速仍然有效。' : '已在发送中的消息仍可能送达。')}>{action}</button>
          </Fragment>
        })}
      </fieldset>
      <h3>Web Push 任务</h3>
      <p>待发布 {queue.pending} · 最长等待 {queue.oldest_seconds} 秒 · 未发布已过期 {queue.expired}</p>
      <p>已发布未完成 {queue.in_flight} · 自发布起最长 {queue.in_flight_seconds} 秒</p>
      <small>已发布未完成仅统计仍有效的任务，含排队、正在处理和失败项，不等于 RabbitMQ 队列积压。</small>
      <h3>推送统计</h3>
      <small>同一次发送可能计入多个范围，不能相加。冷却和暂停按各自范围显示。</small>
      <div className="admin-metrics" tabIndex={0}>
        <table aria-label="推送统计"><thead><tr><th>范围</th><th>冷却</th><th>上限/秒</th><th>已发送</th><th>失败</th><th>过期</th><th>拦截</th></tr></thead>
          <tbody>{guard.scopes.map(row => <tr key={row.scope}><td>{names[row.scope]}</td>
            <td>{row.cooldown_seconds ? `${row.cooldown_seconds} 秒` : '—'}</td><td>{row.rate || '—'}</td>
            <td>{row.sent}</td><td>{row.failed}</td><td>{row.expired}</td><td>{row.blocked}</td>
          </tr>)}</tbody>
        </table>
      </div>
      <h3>访问保护 · {traffic.mode === 'observe' ? '仅观察' : '执行限流'}</h3>
      <p>当前 SSE 连接 {traffic.connections} · 以下为本进程启动以来的统计</p>
      <table aria-label="访问统计"><thead><tr><th>接口</th><th>请求</th><th>超限</th><th>拦截</th></tr></thead>
        <tbody>{(Object.keys(traffic.categories) as (keyof typeof categories)[]).map(key => {
          const row = traffic.categories[key]
          return <tr key={key}><td>{categories[key]}</td><td>{row.requests}</td><td>{row.exceeded}</td><td>{row.blocked}</td></tr>
        })}</tbody>
        <tfoot><tr><th>合计</th><td>{traffic.requests}</td><td>{traffic.exceeded}</td><td>{traffic.blocked}</td></tr></tfoot>
      </table>
      <h3>账号冷却 · {traffic.cooldown_count}</h3>
      {traffic.cooldowns.length ? <>
        <small>仅列前 100 条，编号为匿名标识。剩余时间以刷新时为准。</small>
        <table aria-label="账号冷却">
          <thead><tr><th>编号</th><th>接口</th><th>剩余</th><th>操作</th></tr></thead>
          <tbody>{traffic.cooldowns.map(({ id, category, remaining_seconds }) => <tr key={id}>
            <td>{id.slice(0, 8)}</td><td>{categories[category]}</td><td>{remaining_seconds} 秒</td>
            <td><button disabled={failed || busy} onClick={() => change({ id }, `解除 ${id.slice(0, 8)} 的${categories[category]}冷却`,
              '将重置该账号在此类接口的配额。')}>解除</button></td>
          </tr>)}</tbody>
        </table>
      </> : <p>暂无账号冷却。</p>}
      {traffic.releases.length > 0 && <>
        <h3>本进程最近解除记录</h3>
        <table aria-label="解除记录">
          <thead><tr><th>时间</th><th>编号</th><th>接口</th><th>管理员</th></tr></thead>
          <tbody>{traffic.releases.map(item => <tr key={item.id}>
            <td>{new Date(item.at).toLocaleString('zh-CN')}</td><td>{item.id.slice(0, 8)}</td>
            <td>{categories[item.category]}</td><td>{item.actor}</td>
          </tr>)}</tbody>
        </table>
      </>}
      <h3>最近开关记录</h3>
      {!guard.audit.length ? <p>暂无操作记录。</p> : <table aria-label="开关审计">
        <thead><tr><th>时间</th><th>操作</th><th>管理员</th></tr></thead>
        <tbody>{guard.audit.map((item, i) => <tr key={i}>
          <td>{new Date(item.at).toLocaleString('zh-CN')}</td><td>{item.paused ? '暂停' : '恢复'}{controls[item.scope]}</td><td>{item.actor}</td>
        </tr>)}</tbody>
      </table>}
    </> : !failed && !busy && <p role="status">正在加载运行状态…</p>}
  </div>
}
