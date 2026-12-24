import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'
import { LoginRequired } from '../components/login-required'
import { Choice } from '../components/ui/select'
import { HuntWorlds, type World } from './huntWorlds'
import './account-groups.css'

type Subscription = { world_id: number; rank: string }
type SubscriptionChange = { world_ids: number[]; rank: string; enabled: boolean }
type Group = {
  id: string
  role: 'owner'
  subscriptions: Subscription[]
  group_name: string | null
  group_member_num: number | null
  group_finger_memo: string | null
  group_class_text: string | null
  group_tags: string[] | null
}
type Directory = {
  groups: Group[]
  worlds: World[]
  ranks: string[]
  versions?: Record<string, string>
  partial?: boolean
}
const api = '/api/account/groups'
const denied: Record<number, string> = {
  403: '当前账号没有群管理权限。',
  404: '该群已不可管理，请重新核验。',
  503: '暂时无法通过官方接口核验群主身份。为保护群资料，核验恢复前无法查看或修改群设置。',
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

function Settings({ group, directory, busy, save }: {
  group: Group; directory: Directory; busy: boolean
  save: (id: string, change: SubscriptionChange) => Promise<string>
}) {
  const { worlds, ranks } = directory
  function rankName(rank: string) {
    if (rank === 'S') return '全部 S 级'
    const version = directory.versions?.[rank.slice(0, -1)]
    return version ? `${version} 版本 S 级` : rank
  }
  const [ids, setIds] = useState(() => worlds.length ? [worlds[0].id] : [])
  const [rank, setRank] = useState(ranks[0] ?? '')
  const [notice, setNotice] = useState('')
  const active = new Set<number>()
  for (const s of group.subscriptions) if (s.rank === rank) active.add(s.world_id)
  const pending = ids.filter(id => !active.has(id))
  const multiple = ids.length > 1
  const canSelect = worlds.length > 0 && ranks.length > 0
  const summary = multiple
    ? `所选 ${ids.length} 服中，${ids.length - pending.length} 服已开启此等级订阅。可在下方逐项关闭。`
    : '可多选服务器，一次开启同一狩猎等级的订阅。'

  async function change(request: SubscriptionChange) {
    setNotice('')
    setNotice(await save(group.id, request))
  }

  return <>
    <h3>狩猎消息订阅</h3>
    <p role="status">{notice || (canSelect ? summary : '暂无可新增的订阅选项。')}</p>
    {canSelect && <div className="group-settings">
      <div className="group-field">服务器<HuntWorlds variant="field" worlds={worlds} ids={ids} busy={busy} disabled={busy}
        onChange={next => { setIds(next); setNotice('') }}/></div>
      <label className="group-field">狩猎等级<Choice label="狩猎等级" value={rank} disabled={busy}
        onChange={next => { setRank(next); setNotice('') }}
        options={ranks.map(r => ({ value: r, label: rankName(r) }))}/></label>
      <button className="group-action" disabled={busy || (multiple && !pending.length)} onClick={event => {
        // A fast response can flip the action before the second click lands.
        if (event.detail > 1) return
        if (pending.length) change({ world_ids: pending, rank, enabled: true })
        else if (!multiple) change({ world_ids: ids, rank, enabled: false })
      }}>
        {multiple ? (pending.length ? `开启 ${pending.length} 服订阅` : '所选均已开启')
          : (pending.length ? '开启订阅' : '关闭所选订阅')}
      </button>
    </div>}
    {group.subscriptions.length ? group.subscriptions.map(s => {
      const label = `${worlds.find(w => w.id === s.world_id)?.name ?? `服务器 #${s.world_id}`} · ${rankName(s.rank)}`
      return <div key={`${s.world_id}:${s.rank}`} className="group-sub"><strong>{label}</strong>
        <button className="group-action" aria-label={`关闭订阅：${label}`} disabled={busy}
          onClick={() => change({ world_ids: [s.world_id], rank: s.rank, enabled: false })}>关闭订阅</button>
      </div>
    }) : <p>这个群尚未开启狩猎订阅。</p>}
  </>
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
  async function save(id: string, request: SubscriptionChange) {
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
      if (response.status !== 204) return '未能保存，请核对权限和订阅选项。'
      const { world_ids, rank, enabled } = request
      setDirectory(current => current && {
        ...current,
        groups: current.groups.map(group => {
          if (group.id !== id) return group
          const subscriptions = enabled
            ? group.subscriptions.concat(world_ids.map(world_id => ({ world_id, rank })))
            : group.subscriptions.filter(s => s.rank !== rank || !world_ids.includes(s.world_id))
          return { ...group, subscriptions }
        }),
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
    {error ? <><p role="alert">{error}</p><button className="group-action" onClick={refresh}>重新检查</button></> :
      !directory ? <p role="status">正在核验群管理权限…</p> : !group ?
        <p role="status">当前账号没有已核验的群主记录。仅加入群聊或绑定机器人身份不能获得管理权限。</p> : <>
          {directory.partial && <p role="status">部分群聊暂时无法核验，仅显示核验通过的群聊。请稍后刷新重试。</p>}
          <div className="group-bar"><Choice label="选择群聊" value={group.id} onChange={setSelected}
            options={directory.groups.map(g => ({ value: g.id, label: `${g.group_name?.trim() || '群记录'} #${g.id} · 群主` }))}/></div>
          <GroupCard group={group}/>
          <Settings key={group.id} group={group} directory={directory} busy={busy} save={save}/>
        </>}
  </section>
}
