import { useLayoutEffect, useRef, useState } from 'react'
import { ExternalLink, RefreshCw } from 'lucide-react'
import { useConfirm } from '../components/ui/confirm'
import { Checkbox } from '../components/ui/checkbox'
import { Input } from '../components/ui/field'
import { GalleryPreview, type GalleryMedia } from '../components/ui/gallery-media'
import { date, Pager, usePage } from './adminPage'
import { BanList, BatchGrid, canReview, Reason } from './adminGalleryBatch'
import './adminGallery.css'

const base = '/api/admin/gallery'
const labels = {
  pending: '待审核', publishing: '发布中', failed: '发布失败', approved: '已通过',
  rejected: '已驳回', expired: '已过期', legacy: '历史免审',
}
type Status = keyof typeof labels
type Storage = { count: number; bytes: number; max_count: number; max_bytes: number }
type Action = 'approved' | 'rejected' | 'pending' | 'remove'
export type Photo = GalleryMedia & {
  id: number; owner_id: string | null; created_at: string
  review_status: Status; review_version: number; reviewed_by: string | null; reviewed_at: string | null
  rejection_reason: string | null; size_bytes: number | null; expires_at: string | null; publish_error: string | null
}
type Review = {
  id: number; image_id: number; owner_id: string | null; reviewer_id: string; created_at: string
  previous_status: Status; new_status: Status; reason: string | null
}
export type Page<T> = { items: T[]; total: number; page: number; page_size: number }
export type Access = { deny: (status: number) => void }

function size(bytes: number) {
  if (!bytes) return '0 MiB'
  return bytes < 1024 ** 2 ? `${Math.ceil(bytes / 1024)} KiB` : `${+(bytes / 1024 ** 2).toFixed(2)} MiB`
}

function StorageUsage({ count, bytes, max_count, max_bytes }: Storage) {
  return <div className="ag-storage">
    <strong>本地暂存</strong>
    <label>{count} / {max_count} 张<progress aria-label="暂存张数" value={count} max={max_count}/></label>
    <label title={`${bytes} / ${max_bytes} 字节`}>{size(bytes)} / {size(max_bytes)}
      <progress aria-label="暂存容量" value={bytes} max={max_bytes}/>
    </label>
    {(count >= max_count || bytes >= max_bytes) && <strong role="status">暂存已满，暂停接收上传</strong>}
  </div>
}

function Filter({ logs, value, apply }: { logs?: boolean; value: string; apply: (value: string) => void }) {
  const name = logs ? '图片 ID' : '上传者 UUID'
  return <form className="admin-row ag-filter" onSubmit={event => {
    event.preventDefault()
    apply(new FormData(event.currentTarget).get('filter')!.toString().trim())
  }}>
    <Input key={value} name="filter" defaultValue={value} placeholder={name} aria-label={name}
      inputMode={logs ? 'numeric' : 'text'} autoComplete="off" title={`请输入有效的${name}`}
      pattern={logs ? ' *[1-9][0-9]* *' : ' *[a-fA-F0-9]{8}(-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12} *'}/>
    <button>筛选</button>
    {value && <button type="button" onClick={() => apply('')}>清除</button>}
  </form>
}

function Logs({ deny, initial, close }: Access & { initial: string; close: () => void }) {
  const [image, setImage] = useState(initial)
  const [page, setPage] = useState(1)
  const { data, failed, reload } = usePage<Page<Review>>(`${base}/reviews?page=${page}${image ? `&image_id=${image}` : ''}`, deny)
  return <div className="ag-logs">
    <div className="admin-row ag-bar">
      <button onClick={close}>返回审核</button>
      <h3>审核记录{data && `（${data.total}）`}</h3>
      <Filter logs value={image} apply={id => { setImage(id); setPage(1); reload() }}/>
    </div>
    {failed ? <p role="alert">审核记录加载失败。<button onClick={reload}>重试</button></p>
      : !data ? <p role="status">正在加载审核记录…</p>
      : <>{!data.items.length && <p>暂无审核记录。</p>}
        {data.items.map(entry => <article key={entry.id}>
          <div className="admin-row"><strong>图片 #{entry.image_id}</strong>
            <span>{labels[entry.previous_status]} → {labels[entry.new_status]}</span>
            <time dateTime={entry.created_at}>{date(entry.created_at)}</time>
          </div>
          {entry.reason && <p>驳回原因：{entry.reason}</p>}
          <div className="ag-people"><span>审核人：{entry.reviewer_id}</span><span>上传者：{entry.owner_id ?? '未知'}</span></div>
        </article>)}
        <Pager page={page} more={page * data.page_size < data.total} go={n => { setPage(n); reload() }}/>
      </>}
  </div>
}

function Picture({ photo, save, logs, move, position, total, message }: {
  photo: Photo; save: (action: Action, reason?: string) => void; logs: () => void
  move: (n: number) => void; position: number; total: number; message: string
}) {
  const [ready, setReady] = useState(false)
  const [rejecting, setRejecting] = useState(false)
  const [reason, setReason] = useState('')
  const [confirm, confirmation] = useConfirm()
  const rejectButton = useRef<HTMLButtonElement>(null)
  const status = photo.review_status
  const local = photo.size_bytes != null
  const reviewable = canReview(photo)
  const canReopen = photo.url && (status === 'approved' || status === 'rejected')
  const reopen = status === 'approved' ? '撤销通过' : '重新审核'
  async function change(remove: boolean) {
    if (await confirm({
      title: `确认${remove ? '移除' : reopen}图片 #${photo.id}？`,
      description: remove ? '将移除图片及本地暂存文件，无法恢复。已有审核记录和外部图床文件不受影响。'
        : '图片将回到待审核列表，通过前不会在图库中公开。',
      action: remove ? '移除' : reopen,
    })) save(remove ? 'remove' : 'pending')
  }
  return <div className="ag-work">
    <div className="ag-preview" onLoadCapture={() => setReady(true)} onErrorCapture={() => setReady(false)}>
      <GalleryPreview photo={photo}/>
    </div>
    <div className="ag-details">
      <div className="admin-row ag-title">
        <h3>#{photo.id} · {photo.category}</h3>
        {!local && photo.url && <a href={photo.url} target="_blank" rel="noreferrer">查看原图 <ExternalLink size={15}/></a>}
      </div>
      <div className="admin-row ag-actions">
        {reviewable ? <>
          <button className="admin-primary" disabled={!ready || rejecting} onClick={() => save('approved')}>
            {status === 'failed' ? '重试发布' : '通过'}</button>
          <button className="admin-danger" ref={rejectButton} aria-expanded={rejecting} onClick={() => setRejecting(!rejecting)}>
            {rejecting ? '取消驳回' : '驳回'}</button>
        </> : canReopen && <button onClick={() => change(false)}>{reopen}</button>}
        <button disabled={total < 2} onClick={() => move((position + 1) % total)}>{reviewable ? '跳过' : '下一张'}</button>
      </div>
      <div role="status" className="ag-message">{message}</div>
      {rejecting && <form className="ag-reject" onSubmit={event => {
        event.preventDefault()
        if (reason.trim()) save('rejected', reason.trim())
      }} onKeyDown={event => {
        if (event.key === 'Escape') { setRejecting(false); rejectButton.current?.focus() }
      }}>
        {local && <small>驳回后将删除暂存图片，无法重新审核。</small>}
        <Reason value={reason} change={setReason}/>
        <button className="admin-danger" disabled={!reason.trim()}>确认驳回</button>
      </form>}
      <dl>
        <dt>审核状态</dt><dd>{labels[status]}{status === 'legacy' && '（已公开，尚未审核）'}</dd>
        {photo.rejection_reason && <><dt>驳回原因</dt><dd>{photo.rejection_reason}</dd></>}
        {status === 'failed' && photo.publish_error && <><dt>失败原因</dt><dd>{photo.publish_error}</dd></>}
        {photo.size_bytes != null && <><dt>本地暂存</dt><dd>{size(photo.size_bytes)}</dd></>}
        {status === 'pending' && photo.expires_at && <><dt>到期时间</dt><dd>{date(photo.expires_at)}</dd></>}
        {photo.width && photo.height && <><dt>图片尺寸</dt><dd>{photo.width} × {photo.height}</dd></>}
        {photo.is_animated && <><dt>动图</dt><dd>{photo.frame_count} 帧 · {(photo.duration_ms ?? 0) / 1000} 秒</dd></>}
        <dt>上传时间</dt><dd>{date(photo.created_at)}</dd>
        <dt>上传者</dt><dd>{photo.owner_id ?? '未知'}</dd>
        {photo.reviewed_at && <><dt>审核时间</dt><dd>{date(photo.reviewed_at)}</dd></>}
        {photo.reviewed_by && <><dt>审核人</dt><dd>{photo.reviewed_by}</dd></>}
      </dl>
      <div className="admin-row">
        <button onClick={logs}>本图审核记录</button>
        {status !== 'publishing' && <button className="admin-danger" onClick={() => change(true)}>移除</button>}
      </div>
      {confirmation}
    </div>
  </div>
}

export default function Gallery({ deny }: Access) {
  const [logs, setLogs] = useState<string>()
  const [bans, setBans] = useState(false)
  const [single, setSingle] = useState(false)
  const [status, setStatus] = useState<Status>('pending')
  const [owner, setOwner] = useState('')
  const [category, setCategory] = useState({ text: '', exact: false })
  const [page, setPage] = useState(1)
  const [index, setIndex] = useState(0)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const work = useRef<HTMLDivElement>(null)
  const restoreFocus = useRef(false)
  const stats = usePage<Record<Status, number> & { storage: Storage }>(`${base}/stats`, deny)
  const params = new URLSearchParams({ status, page: String(page) })
  if (owner) params.set('owner_id', owner)
  if (category.text) params.set(category.exact ? 'category' : 'keyword', category.text)
  const { data, failed, reload } = usePage<Page<Photo> & { categories?: string[] }>(`${base}?${params}`, deny)
  const photo = data?.items[index]
  const position = data ? (page - 1) * data.page_size + index : 0
  useLayoutEffect(() => {
    if (!restoreFocus.current || (!data && !failed)) return
    restoreFocus.current = false
    work.current?.focus({ preventScroll: true })
    work.current?.scrollIntoView({ block: 'start' })
  }, [photo, data, failed, logs, single])

  function move(n: number, refresh = false) {
    const size = data?.page_size ?? 1
    const next = Math.floor(n / size) + 1
    restoreFocus.current = true
    setPage(next)
    setIndex(n % size)
    if (refresh || page !== next) reload()
    if (refresh) stats.reload()
    else setMessage('')
  }
  function filterCategory(text: string, exact: boolean) {
    setCategory({ text, exact })
    setSingle(false)
    setMessage('')
    move(0, true)
  }
  async function save(action: Action, reason?: string) {
    if (!photo || !data) return
    setBusy(true)
    setMessage('正在提交…')
    try {
      const response = action === 'remove' ? await fetch(`/api/image/${photo.id}`, { method: 'DELETE' })
        : await fetch(`${base}/${photo.id}/review`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ status: action, version: photo.review_version, reason: reason ?? null }),
        })
      if (response.status === 401 || response.status === 403) return deny(response.status)
      if (response.status === 422) return setMessage('未保存，请检查审核内容。')
      if (response.status === 404 || response.status === 409) {
        setMessage(`图片 #${photo.id} 已移除或状态已变化，未保存。请重新核对。`)
      } else if (response.ok) {
        const result = action === 'remove' ? '已移除' : action === 'pending' ? '已退回待审核'
          : action === 'approved' && photo.size_bytes != null ? '已加入发布队列' : labels[action]
        setMessage(`图片 #${photo.id} ${result}。`)
      } else throw new Error()
    } catch {
      setMessage(`无法确认图片 #${photo.id} 的操作结果，请核对最新状态。`)
    } finally {
      setBusy(false)
    }
    // A decision removes this row from the filtered queue. Its successor takes the same offset.
    move(position + 1 < data.total ? position : 0, true)
  }

  if (bans) return <BanList deny={deny} close={() => { setBans(false); setMessage(''); move(position, true) }}/>
  if (logs !== undefined) return <Logs deny={deny} initial={logs} close={() => { setLogs(undefined); setMessage(''); move(position, true) }}/>
  return <fieldset className="ag" disabled={busy}>
    <div className="admin-row admin-head">
      <div className="filters" role="group" aria-label="全站图片状态">
        {(Object.keys(labels) as Status[]).map(key => <button key={key} aria-pressed={status === key}
          onClick={() => { setStatus(key); setSingle(false); setMessage(''); move(0, true) }}>
          {labels[key]} <span>{stats.data?.[key] ?? '—'}</span>
        </button>)}
      </div>
      <div className="admin-row">
        <button onClick={() => setLogs('')}>审核记录</button>
        <button onClick={() => setBans(true)}>封禁名单</button>
        <button aria-label="刷新图库" onClick={() => { setMessage(''); move(position, true) }}><RefreshCw size={17}/></button>
      </div>
    </div>
    {stats.failed && <p role="alert">全站统计加载失败。<button onClick={stats.reload}>重试</button></p>}
    {stats.data && <StorageUsage {...stats.data.storage}/>}
    <div className="admin-row ag-bar">
      <form className="admin-row ag-category" key={JSON.stringify(category)} onSubmit={event => {
        event.preventDefault()
        const form = new FormData(event.currentTarget)
        filterCategory(String(form.get('category')).trim(), form.has('exact'))
      }}>
        <Input name="category" aria-label="图片分类" placeholder="输入或选择分类" maxLength={32}
          defaultValue={category.text} autoComplete="off" list="ag-categories"/>
        <datalist id="ag-categories">
          {data?.categories?.map(name => <option key={name} value={name}/>)}
        </datalist>
        <Checkbox name="exact" defaultChecked={category.exact}>精确分类</Checkbox>
        <button>筛选分类</button>
        {category.text && <button type="button" onClick={() => filterCategory('', false)}>清除分类</button>}
      </form>
      <Filter value={owner} apply={id => { setOwner(id); setSingle(false); setMessage(''); move(0, true) }}/>
      {category.text && <small>{category.exact ? '精确分类' : '分类包含'}：{category.text}</small>}
      {(owner || category.text) && <small>上方为全站数量</small>}
      {status === 'publishing' && <small>发布中不能审核或移除。请刷新图库查看结果。</small>}
      {status === 'failed' && <small>图片仍在本地暂存，请重试发布或驳回。</small>}
      {data && photo && <div className="admin-row ag-position">
        {single && <button disabled={!position} onClick={() => move(position - 1)}>上一张</button>}
        <span>{single ? `${position + 1} / ${data.total}` : `共 ${data.total} 张`}</span>
        <button onClick={() => { setSingle(!single); move(position) }}>{single ? '返回瀑布流' : '大图审核'}</button>
      </div>}
    </div>
    <div ref={work} tabIndex={-1} className="ag-stage" role="region" aria-label="图片审核">
      {(!photo || !single) && message && <div className="ag-message" role="status">{message}</div>}
      {failed ? <p role="alert">图片加载失败。<button onClick={reload}>重试</button></p>
        : !data ? <p role="status" className="ag-loading">正在加载图库…</p>
        : !photo ? data.total ? <p>列表已变化。<button onClick={() => move(0)}>返回第一张</button></p>
          : <p role="status">{owner ? '该上传者' : ''}暂无{labels[status]}图片。</p>
        : <>
          <div hidden={single}>
            <BatchGrid photos={data.items} deny={deny} setBusy={setBusy}
              open={i => { setSingle(true); move((page - 1) * data.page_size + i) }}
              finish={(feedback, removed) => {
                setMessage(feedback)
                const start = (page - 1) * data.page_size
                move(start < data.total - removed ? start : Math.max(0, start - data.page_size), true)
              }}/>
          </div>
          {single && <Picture key={photo.id} photo={photo} save={save} logs={() => setLogs(String(photo.id))}
            move={move} position={position} total={data.total} message={message}/>}
        </>}
    </div>
    {data && <Pager page={page} more={page * data.page_size < data.total} go={n => move((n - 1) * data.page_size)}/>}
  </fieldset>
}
