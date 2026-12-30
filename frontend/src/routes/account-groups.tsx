import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'
import { LoginRequired } from '../components/login-required'
import { Button } from '../components/ui/button'
import { Choice } from '../components/ui/select'
import { GroupSubscriptions, type Batch, type Catalog, type OptIns } from './group-subscriptions'
import './account-groups.css'

type Group = OptIns & {
  id: string
  role: 'owner'
  group_name: string | null
  group_member_num: number | null
  group_finger_memo: string | null
  group_class_text: string | null
  group_tags: string[] | null
}
type Directory = Catalog & {
  groups: Group[]
  partial?: boolean
}
const api = '/api/account/groups'
const denied: Record<number, string> = {
  403: '当前账号没有群管理权限。',
  404: '该群已不可管理，请重新核验。',
  503: '暂时无法通过官方接口核验群主身份。为保护群资料，核验恢复前无法查看或修改群设置。',
}

function groupLabel(group: Group) {
  return `#${group.id} · 群主 · ${group.group_name?.trim() || '群记录'}`
}

function GroupCard({ group }: { group: Group }) {
  const memo = group.group_finger_memo?.trim()
  const category = group.group_class_text?.trim()
  const tags = group.group_tags?.map(tag => tag.trim()).filter(Boolean)
  return <section className="group-card" aria-label="群资料">
    <div className="group-sub">
      <h3><bdi>{group.group_name?.trim() || `群记录 #${group.id}`}</bdi></h3>
      <strong>{group.group_member_num == null ? '人数未知' : `${group.group_member_num} 人`}</strong>
    </div>
    {memo && <p className="group-memo"><bdi>{memo}</bdi></p>}
    {category && <p>分类：<bdi>{category}</bdi></p>}
    {!!tags?.length && <ul aria-label="群标签">{tags.map((tag, index) =>
      <li key={index}><bdi>{tag}</bdi></li>)}</ul>}
  </section>
}

function updated(group: Group, request: Batch): Group {
  if (request.kind === 'fate') {
    const changed = new Set(request.changes.map(c => c.target_id))
    const kept = group.fate_subscriptions.filter(s => !changed.has(s.target_id))
    return { ...group, fate_subscriptions: kept.concat(request.changes.flatMap(({ target_id, world_ids }) =>
      world_ids.map(world_id => ({ target_id, world_id })))) }
  }
  const changed = new Set(request.changes.map(c => c.rank))
  const kept = group.subscriptions.filter(s => !changed.has(s.rank))
  return { ...group, subscriptions: kept.concat(request.changes.flatMap(({ rank, world_ids }) =>
    world_ids.map(world_id => ({ rank, world_id })))) }
}

export default function GroupPage() {
  const [directory, setDirectory] = useState<Directory>()
  const [selected, setSelected] = useState('')
  const [error, setError] = useState<string | 401>('')
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(0)
  const writing = useRef(false)
  const recheck = useRef(false)
  function refresh() {
    setDirectory(undefined)
    setError('')
    // Hide private data immediately, but don't read a pre-commit snapshot.
    if (writing.current) recheck.current = true
    else setRevision(n => n + 1)
  }
  async function save(id: string, request: Batch) {
    if (writing.current) return ''
    writing.current = true
    setBusy(true)
    try {
      const response = await fetch(`${api}/${encodeURIComponent(id)}/subscriptions`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(request),
      })
      if (response.status === 401 || denied[response.status]) {
        recheck.current = false
        setDirectory(undefined)
        setError(response.status === 401 ? 401 : denied[response.status])
        return ''
      }
      if (response.status === 409) {
        setDirectory(undefined)
        setError('群订阅已在其他页面修改，请重新检查后再保存。')
        return ''
      }
      if (response.status !== 204) return '未能保存，请核对权限和订阅选项。'
      setDirectory(current => current && {
        ...current,
        groups: current.groups.map(group => group.id === id ? updated(group, request) : group),
      })
      return ''
    } catch {
      return '网络异常，请核对最新订阅状态。'
    } finally {
      writing.current = false
      setBusy(false)
      if (recheck.current) {
        recheck.current = false
        setRevision(n => n + 1)
      }
    }
  }
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      const response = await fetch(api, { cache: 'no-store', signal: controller.signal })
      if (controller.signal.aborted) return
      if (response.status === 401) return setError(401)
      if (denied[response.status]) return setError(denied[response.status])
      if (!response.ok) throw new Error()
      const data: Directory = await response.json()
      if (!data.groups.every(g => g.role === 'owner')) throw new Error()
      if (!controller.signal.aborted) setDirectory(data)
    }
    load().catch(() => { if (!controller.signal.aborted) setError('暂时无法读取群聊，请稍后重试。') })
    return () => controller.abort()
  }, [revision])
  useEffect(() => {
    const restore = () => { if (!document.hidden) refresh() }
    document.addEventListener('visibilitychange', restore)
    return () => document.removeEventListener('visibilitychange', restore)
  }, [])
  if (error === 401) return <LoginRequired returnTo="/account/groups/" />
  const group = directory?.groups.find(g => g.id === selected) ?? directory?.groups[0]
  return <section className="wrap panel group-center" aria-label="群管理">
    <div className="group-bar"><h2>我的群聊</h2><Link to="/account/">返回个人中心</Link></div>
    {error ? <><p role="alert">{error}</p><Button onClick={refresh}>重新检查</Button></> :
      !directory ? <p role="status">正在核验群管理权限…</p> : !group ?
        <p role="status">当前账号没有已核验的群主记录。仅加入群聊或绑定机器人身份不能获得管理权限。</p> : <>
          {directory.partial && <p className="group-warning" role="status">部分群聊暂时无法核验，仅显示核验通过的群聊。请稍后刷新重试。</p>}
          <div className="group-switch">
            <Choice label="选择群聊" value={group.id} onChange={setSelected} disabled={busy}
              options={directory.groups.map(g => ({ value: g.id, label: groupLabel(g) }))}/>
            <span>订阅只影响当前 QQ 群，不会更改网页通知。</span>
          </div>
          <GroupCard group={group}/>
          <GroupSubscriptions key={group.id} group={group} groupLabel={groupLabel(group)} directory={directory} busy={busy}
            save={request => save(group.id, request)}/>
        </>}
  </section>
}
