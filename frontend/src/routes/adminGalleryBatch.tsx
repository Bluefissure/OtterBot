import { useLayoutEffect, useRef, useState } from 'react'
import { Checkbox } from '../components/ui/checkbox'
import { useConfirm } from '../components/ui/confirm'
import { Textarea } from '../components/ui/field'
import { GalleryTile } from '../components/ui/gallery-media'
import type { Access, Page, Photo } from './adminGallery'
import { date, Pager, usePage } from './adminPage'

const base = '/api/admin/gallery'
const presets = ['分类与图片不符', '图片模糊或无法打开', '包含广告或推广', '含有不适宜公开的内容']
type Ban = { owner_id: string; reason: string; created_at: string; actor_id: string }
type Decision = 'approved' | 'rejected' | 'ban'

export function canReview({ review_status }: Photo) {
  return review_status === 'pending' || review_status === 'legacy' || review_status === 'failed'
}

export function Reason({ value, change, ban }: { value: string; change: (text: string) => void; ban?: boolean }) {
  return <>
    <label htmlFor="ag-reason">{ban ? '封禁原因' : '驳回原因（上传者可见）'}</label>
    {!ban && <div className="admin-row">{presets.map(text => <button key={text} type="button" aria-pressed={value === text}
      onClick={() => change(text)}>{text}</button>)}</div>}
    <Textarea id="ag-reason" required maxLength={500} rows={3} value={value}
      placeholder={ban ? '说明封禁该上传者的原因' : '选择常用原因，或输入具体说明'} onChange={event => change(event.target.value)}/>
    <small>{value.length} / 500</small>
  </>
}

function BatchDialog({ action, count, owners, local, retry, cancel, submit }: {
  action: Decision; count: number; owners: number; local: number; retry: boolean
  cancel: () => void; submit: (reason: string) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [reason, setReason] = useState('')
  const ban = action === 'ban'
  const approve = action === 'approved'
  const label = ban ? '封禁' : !approve ? '驳回' : retry ? '重试发布' : '通过'
  useLayoutEffect(() => { dialog.current?.showModal() }, [])
  return <dialog ref={dialog} className="ag-dialog" aria-labelledby="ag-confirm-title" onClose={cancel}>
    <form className="ag-reject" onSubmit={event => {
      event.preventDefault()
      if (!approve && !reason.trim()) return
      dialog.current?.close()
      submit(reason.trim())
    }}>
      <h3 id="ag-confirm-title">确认{label}{ban ? ` ${owners} 位上传者` : ` ${count} 张图片`}？</h3>
      <p>{ban ? `已选 ${count} 张图片，已合并重复上传者并排除未知上传者。封禁后将禁止新上传，不改变已有图片的状态。`
        : approve ? '所选图片发布成功后将在图库中公开。' : '所选图片将不再公开，上传者可查看以下原因。'}</p>
      {!ban && local > 0 && <p>{local} 张本地暂存图片{approve ? '将加入发布队列。' : '将被删除，无法重新审核。'}</p>}
      {!approve && <Reason value={reason} change={setReason} ban={ban}/>}
      <div className="admin-row">
        <button type="button" onClick={() => dialog.current?.close()}>取消</button>
        <button className={approve ? 'admin-primary' : 'admin-danger'} disabled={!approve && !reason.trim()}>确认{label}</button>
      </div>
    </form>
  </dialog>
}

function Tile({ photo, checked, toggle, open, loaded }: {
  photo: Photo; checked: boolean; toggle: () => void; open: () => void; loaded: (ready: boolean) => void
}) {
  const view = photo.url ? '大图' : '详情'
  return <div className="ag-tile" data-checked={checked}>
    <Checkbox aria-label={`选择图片 #${photo.id}`} checked={checked} onChange={toggle}>
      <span className="ag-media" onLoadCapture={() => loaded(true)} onErrorCapture={() => loaded(false)}>
        <GalleryTile photo={photo}/>
      </span>
      <span className="ag-caption">#{photo.id} · {photo.category}</span>
    </Checkbox>
    <button aria-label={`查看${view} #${photo.id}`} onClick={open}>{view}</button>
  </div>
}

// The grid unmounts on every page reload, including conflicts, so selections never outlive their versions.
export function BatchGrid({ photos, deny, open, setBusy, finish }: Access & {
  photos: Photo[]; open: (index: number) => void; setBusy: (busy: boolean) => void
  finish: (message: string, removed: number) => void
}) {
  const [selected, setSelected] = useState(() => new Set<number>())
  const [ready, setReady] = useState(() => new Set<number>())
  const [action, setAction] = useState<Decision>()
  const [message, setMessage] = useState('')
  const picked = photos.filter(photo => selected.has(photo.id))
  const owners = new Set<string>()
  for (const photo of picked) if (photo.owner_id) owners.add(photo.owner_id)
  const reviewable = canReview(photos[0])
  const retry = photos[0].review_status === 'failed'
  const local = picked.reduce((count, photo) => count + Number(photo.size_bytes != null), 0)
  const waiting = reviewable && picked.some(photo => !ready.has(photo.id))
  async function submit(reason: string) {
    const ban = action === 'ban'
    const body = ban ? { owner_ids: [...owners], reason } : {
      items: picked.map(({ id, review_version }) => ({ id, version: review_version })), status: action, reason: reason || null,
    }
    setBusy(true)
    setMessage('正在提交…')
    try {
      const response = await fetch(`${base}/${ban ? 'bans' : 'batch'}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      })
      if (response.status === 401 || response.status === 403) return deny(response.status)
      if (response.status === 404 || response.status === 409 || response.status === 422) {
        return finish('批量操作未保存。请核对最新列表和操作内容后重新选择。', 0)
      }
      if (!response.ok) throw new Error()
      const { count } = await response.json()
      finish(ban ? `新增封禁 ${count} 位上传者，图片状态未改变。`
        : action === 'rejected' ? `已驳回 ${count} 张图片。`
        : local ? `已提交 ${count} 张图片，其中 ${local} 张已加入发布队列。`
        : `已通过 ${count} 张图片。`, ban ? 0 : count)
    } catch {
      finish('无法确认批量操作结果，请核对最新状态。', 0)
    } finally {
      setBusy(false)
    }
  }
  return <>
    <div className="admin-row ag-batch">
      <Checkbox checked={selected.size === photos.length} indeterminate={selected.size > 0 && selected.size < photos.length}
        onChange={event => setSelected(new Set(event.target.checked ? photos.map(photo => photo.id) : []))}>全选本页</Checkbox>
      <span>已选 {selected.size} 张</span>
      <button disabled={!selected.size} onClick={() => setSelected(new Set())}>清空</button>
      <div className="admin-row ag-bulk-actions">
        {reviewable && <>
          <button className="admin-primary" disabled={!selected.size || waiting} onClick={() => setAction('approved')}>
            {retry ? '批量重试' : '批量通过'}</button>
          <button className="admin-danger" disabled={!selected.size} onClick={() => setAction('rejected')}>批量驳回</button>
        </>}
        <button className="admin-danger" disabled={!owners.size} onClick={() => setAction('ban')}>封禁上传者</button>
      </div>
      {waiting && <small>请先浏览所选图片，未加载成功的图片不能发布。</small>}
      {selected.size > 0 && !owners.size && <small>所选图片的上传者未知，无法封禁。</small>}
      {message && <span role="status">{message}</span>}
    </div>
    <div className="ag-grid">{photos.map((photo, i) => <Tile key={photo.id} photo={photo} checked={selected.has(photo.id)}
      loaded={ok => {
        if (!reviewable) return
        setReady(previous => {
          if (previous.has(photo.id) === ok) return previous
          const next = new Set(previous)
          if (ok) next.add(photo.id)
          else next.delete(photo.id)
          return next
        })
      }}
      toggle={() => {
        const next = new Set(selected)
        if (next.has(photo.id)) next.delete(photo.id)
        else next.add(photo.id)
        setSelected(next)
      }} open={() => open(i)}/>)}</div>
    {action && <BatchDialog action={action} count={selected.size} owners={owners.size} local={local} retry={retry}
      cancel={() => setAction(undefined)} submit={submit}/>}
  </>
}

export function BanList({ deny, close }: Access & { close: () => void }) {
  const [page, setPage] = useState(1)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [confirm, confirmation] = useConfirm()
  const { data, failed, reload } = usePage<Page<Ban>>(`${base}/bans?page=${page}`, deny)
  async function unban(owner: string) {
    if (!await confirm({ title: '确认解除封禁？', description: `上传者 ${owner} 将可以再次上传图片。`, action: '解除封禁' })) return
    setBusy(true)
    setMessage('正在提交…')
    try {
      const response = await fetch(`${base}/bans/${owner}`, { method: 'DELETE' })
      if (response.status === 401 || response.status === 403) return deny(response.status)
      if (response.status !== 204 && response.status !== 404) throw new Error()
      setMessage(response.status === 204 ? '已解除封禁。' : '该上传者已不在封禁名单中。')
      if (page > 1 && data?.items.length === 1) setPage(page - 1)
    } catch {
      setMessage('无法确认解封结果，请核对最新名单。')
    } finally {
      setBusy(false)
    }
    reload()
  }
  return <fieldset disabled={busy} className="ag-logs">
    <div className="admin-row ag-bar">
      <button onClick={close}>返回审核</button>
      <h3>封禁名单{data && `（${data.total}）`}</h3>
    </div>
    {message && <div role="status">{message}</div>}
    {failed ? <p role="alert">封禁名单加载失败。<button onClick={reload}>重试</button></p>
      : !data ? <p role="status">正在加载封禁名单…</p>
      : <>{!data.items.length && <p>暂无封禁记录。</p>}
        {data.items.map(entry => <article key={entry.owner_id}>
          <div className="admin-row"><strong>上传者：{entry.owner_id}</strong>
            <time dateTime={entry.created_at}>{date(entry.created_at)}</time>
            <button onClick={() => unban(entry.owner_id)}>解除封禁</button>
          </div>
          <p>封禁原因：{entry.reason}</p>
          <div className="ag-people">操作人：{entry.actor_id}</div>
        </article>)}
        <Pager page={page} more={page * data.page_size < data.total} go={n => { setPage(n); setMessage(''); reload() }}/>
      </>}
    {confirmation}
  </fieldset>
}
