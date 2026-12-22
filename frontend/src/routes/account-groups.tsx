import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { Choice } from '../components/ui/select'
import './account-groups.css'

type Subscription = { world_id: number; rank: string }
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
  worlds: { id: number; name: string }[]
  ranks: string[]
  versions?: Record<string, string>
  partial?: boolean
}
const api = '/api/account/groups'
const denied: Record<number, string> = {
  401: '请先登录个人中心，再查看你有权管理的群聊。',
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

function Settings({ group, directory, refresh }: {
  group: Group; directory: Directory; refresh: (message: string, status?: number) => void
}) {
  const { worlds, ranks } = directory
  function rankName(rank: string) {
    if (rank === 'S') return '全部 S 级'
    const version = directory.versions?.[rank.slice(0, -1)]
    return version ? `${version} 版本 S 级` : rank
  }
  const [world, setWorld] = useState(String(worlds[0]?.id ?? ''))
  const [rank, setRank] = useState(ranks[0] ?? '')
  const [busy, setBusy] = useState(false)
  const enabled = group.subscriptions.some(s => String(s.world_id) === world && s.rank === rank)

  async function change(subscription: Subscription, enable: boolean) {
    setBusy(true)
    try {
      const response = await fetch(`${api}/${encodeURIComponent(group.id)}/subscriptions`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...subscription, enabled: enable }),
      })
      refresh(response.status === 204 ? (enable ? '已开启订阅。' : '已关闭订阅。') : '未能保存，请核对权限和订阅选项。', response.status)
    } catch { refresh('网络异常，请核对最新订阅状态。') }
  }

  return <>
    <h3>狩猎消息订阅</h3>
    <p>为群记录 #{group.id} 配置狩猎推送。每个服务器和等级单独开关，关闭一项不会影响其他订阅。</p>
    {worlds.length && ranks.length ? <div className="group-settings">
      <label>服务器<Choice label="服务器" value={world} onChange={setWorld} disabled={busy}
        options={worlds.map(w => ({ value: String(w.id), label: w.name }))}/></label>
      <label>狩猎等级<Choice label="狩猎等级" value={rank} onChange={setRank} disabled={busy}
        options={ranks.map(r => ({ value: r, label: rankName(r) }))}/></label>
      <button className="group-action" disabled={busy || enabled} onClick={() => change({ world_id: Number(world), rank }, true)}>
        {enabled ? '已订阅' : '开启订阅'}
      </button>
    </div> : <p>暂无可新增的订阅选项。</p>}
    {group.subscriptions.length ? group.subscriptions.map(s => {
      const label = `${worlds.find(w => w.id === s.world_id)?.name ?? `服务器 #${s.world_id}`} · ${rankName(s.rank)}`
      return <div key={`${s.world_id}:${s.rank}`} className="group-sub"><strong>{label}</strong>
        <button className="group-action" aria-label={`关闭订阅：${label}`} disabled={busy} onClick={() => change(s, false)}>关闭订阅</button>
      </div>
    }) : <p>这个群尚未开启狩猎订阅。</p>}
  </>
}

export default function GroupPage() {
  const [directory, setDirectory] = useState<Directory>()
  const [selected, setSelected] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [revision, setRevision] = useState(0)
  function refresh(message: string, status = 0) {
    setDirectory(undefined)
    setError(denied[status] ?? '')
    setNotice(message)
    if (!denied[status]) setRevision(n => n + 1)
  }
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      const response = await fetch(api, { cache: 'no-store', signal: controller.signal })
      if (controller.signal.aborted) return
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
    const restore = () => { if (!document.hidden) refresh('') }
    document.addEventListener('visibilitychange', restore)
    return () => document.removeEventListener('visibilitychange', restore)
  }, [])
  const group = directory?.groups.find(g => g.id === selected) ?? directory?.groups[0]
  return <section className="wrap panel group-center" aria-label="群管理">
    <div className="group-bar"><h2>我的群聊</h2><Link to="/account/">返回个人中心</Link></div>
    {error ? <><p role="alert">{error}</p><button className="group-action" onClick={() => refresh('')}>重新检查</button></> :
      !directory ? <p role="status">正在核验群管理权限…</p> : !group ?
        <p role="status">当前账号没有已核验的群主记录。仅加入群聊或绑定机器人身份不能获得管理权限。</p> : <>
          <p>仅显示官方实时核验通过的群主记录。群记录编号是站内标识，不是 QQ 群号。</p>
          {directory.partial && <p role="status">部分群聊暂时无法核验，仅显示核验通过的群聊。请稍后刷新重试。</p>}
          <div className="group-bar"><Choice label="选择群聊" value={group.id} onChange={id => { setSelected(id); setNotice('') }}
            options={directory.groups.map(g => ({ value: g.id, label: `${g.group_name?.trim() || '群记录'} #${g.id} · 群主` }))}/></div>
          <GroupCard group={group}/>
          {notice && <p role="status">{notice}</p>}
          <Settings key={group.id} group={group} directory={directory} refresh={refresh}/>
        </>}
  </section>
}
