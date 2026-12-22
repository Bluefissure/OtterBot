import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Camera, ChevronLeft, ChevronRight, ExternalLink, Images, LogIn, Trash2, Upload, X } from 'lucide-react'
import { Choice } from '../components/ui/select'
import './image.css'

type Photo = { id: number; category: string; url: string; mine: boolean }
type Page = { items: Photo[]; next: number | null; categories: string[]; upload: boolean }
const api = '/api/image'

async function failure(response: Response) {
  const body = await response.json().catch(() => null)
  return typeof body?.detail === 'string' ? body.detail : `图库暂时无法访问（${response.status}）`
}

function Picture({ photo }: { photo: Photo }) {
  const [failed, setFailed] = useState(false)
  return failed ? <span className="ig-broken">外链图片暂不可用</span> :
    <img src={photo.url} alt={photo.category} loading="lazy" referrerPolicy="no-referrer" onError={() => setFailed(true)} />
}

function GalleryLogin() {
  const [status, setStatus] = useState<'loading' | 'available' | 'disabled' | 'error'>('loading')
  useEffect(() => {
    if (status !== 'loading') return
    const controller = new AbortController()
    async function check() {
      const response = await fetch('/api/account/status', { signal: controller.signal })
      if (!response.ok) throw new Error()
      const data = await response.json()
      const available = data.email_available === true || data.login_available === true
      if (!controller.signal.aborted) setStatus(available ? 'available' : 'disabled')
    }
    check().catch(() => { if (!controller.signal.aborted) setStatus('error') })
    return () => controller.abort()
  }, [status])

  return <div className="ig-empty" role="status"><Camera size={44} /><h2>登录后浏览獭之图库</h2>
    {status === 'loading' && <p>正在检查登录方式…</p>}
    {status === 'available' && <a className="ig-primary" href="/account/"><LogIn size={17} />前往账号中心登录</a>}
    {status === 'disabled' && <p>本站暂未开放登录，无法浏览图库。</p>}
    {status === 'error' && <p>无法检查登录方式。<button onClick={() => setStatus('loading')}>重试</button></p>}
  </div>
}

export default function ImageGallery() {
  const [page, setPage] = useState<Page>()
  const [mine, setMine] = useState(false)
  const [category, setCategory] = useState('')
  const [keyword, setKeyword] = useState('')
  const [draft, setDraft] = useState('')
  const [uploadCategory, setUploadCategory] = useState('')
  const [revision, refresh] = useState(0)
  const [cursor, setCursor] = useState<number>()
  const [loading, setLoading] = useState(true)
  const [locked, setLocked] = useState(false)
  const [error, setError] = useState('')
  const [modalError, setModalError] = useState('')
  const [busy, setBusy] = useState(false)
  const [index, setIndex] = useState<number | null>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const photo = index === null ? undefined : page?.items[index]

  function reset() {
    setPage(undefined)
    setCursor(undefined)
    setLoading(true)
    refresh(n => n + 1)
  }
  function lock() {
    dialog.current?.close()
    setLocked(true)
    setPage(undefined)
  }
  useEffect(() => {
    const controller = new AbortController()
    const params = new URLSearchParams({ category, mine: String(mine) })
    if (keyword) params.set('keyword', keyword)
    if (cursor) params.set('before', String(cursor))
    setLoading(true)
    setError('')
    async function load() {
      try {
        const response = await fetch(`${api}?${params}`, { signal: controller.signal })
        if (response.status === 401) return lock()
        if (!response.ok) throw new Error(await failure(response))
        const data: Page = await response.json()
        if (!controller.signal.aborted) setPage(old => cursor && old ? { ...data, items: old.items.concat(data.items) } : data)
      } catch (e) {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : '加载失败')
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }
    void load()
    return () => controller.abort()
  }, [category, keyword, mine, cursor, revision])

  function search(term: string) {
    setDraft(term)
    if (term === keyword && !category) return
    setKeyword(term)
    setCategory('')
    reset()
  }

  function open(i: number | null) {
    setIndex(i)
    if (i === null) setUploadCategory(page?.categories.includes(category) ? category : '')
    setModalError('')
    dialog.current?.showModal()
  }
  async function change(path: string, options: RequestInit) {
    setBusy(true)
    setModalError('')
    try {
      const response = await fetch(path, options)
      if (response.status === 401) return lock()
      if (!response.ok) return setModalError(await failure(response))
      dialog.current?.close()
      if (options.method === 'POST') {
        setMine(true)
        setKeyword('')
        setDraft('')
        setCategory('')
      }
      reset()
    } catch {
      setModalError('网络中断，操作结果未知，请刷新图库查看。')
    } finally {
      setBusy(false)
    }
  }
  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const file = form.get('file') as File
    if (file.size > 8388608) return setModalError('图片大小不能超过 8 MiB。')
    const name = uploadCategory || form.get('newCategory')?.toString().trim()
    if (!name) return setModalError('请输入分类名称。')
    const params = new URLSearchParams({ category: name, public_consent: String(form.has('public')) })
    void change(`${api}?${params}`, { method: 'POST', body: file })
  }

  return <section className="wrap panel ig">
    {locked ? <GalleryLogin /> : <>
      <div className="ig-toolbar">
        <h2><Images /> 水獭相册</h2>
        <button aria-pressed={mine} onClick={() => { setMine(!mine); reset() }}>我的上传</button>
        {page?.upload && <button className="ig-primary" onClick={() => open(null)}><Upload size={16} />上传图片</button>}
      </div>
      <form className="ig-search" role="search" onSubmit={event => { event.preventDefault(); search(draft.trim()) }}>
        <input type="search" aria-label="按分类关键词搜索图片" placeholder="输入分类关键词" maxLength={32}
          value={draft} onChange={event => {
            const value = event.target.value
            if (!value && keyword) search('')
            else setDraft(value)
          }} />
        <button className="ig-primary">搜索</button>
        {(keyword || draft) && <button type="button" onClick={() => search('')}>清空</button>}
      </form>
      {page && <>
        {!page.upload && <p>未配置 S.EE 图床，暂不可上传。</p>}
        {keyword && <p role="status">搜索结果：{keyword}</p>}
        <div className="ig-filters">{['', ...page.categories].map(c => <button key={c} aria-pressed={!keyword && category === c}
          onClick={() => { setKeyword(''); setDraft(''); setCategory(c); reset() }}>{c || '全部分类'}</button>)}
          {category && !page.categories.includes(category) && <span>{category}</span>}</div>
        {page.items.length ? <div className="ig-grid">{page.items.map((item, i) =>
          <button key={item.id} onClick={() => open(i)}><Picture photo={item} /><span>{item.category}</span></button>
        )}</div> : <div className="ig-empty"><Camera size={42} /><p>{keyword ? '没有匹配的图片' : mine ? '还没有符合条件的上传' : '这里还没有图片'}</p></div>}
      </>}
      <div className="ig-foot" role="status">{loading ? '正在加载…' : error ? <>{error} <button onClick={() => refresh(n => n + 1)}>重试</button></> :
        page?.next ? <button onClick={() => setCursor(page.next!)}>加载更多</button> : !!page?.items.length && '已全部加载'}</div>
    </>}
    <dialog ref={dialog} aria-label={photo ? '图片预览' : '上传图片'} onCancel={e => { if (busy) e.preventDefault() }}
      onClose={() => { setIndex(null); dialog.current?.querySelector('form')?.reset() }}>
      <div className="ig-toolbar"><h2>{photo?.category || '上传图片'}</h2><button disabled={busy} aria-label="关闭" onClick={() => dialog.current?.close()}><X /></button></div>
      {photo && index !== null && page ? <>
        <Picture key={photo.id} photo={photo} />
        <p>浏览图库需要登录。原图由外部图床托管，持有直链的人可能无需登录即可查看。</p>
        <div className="ig-actions">
          <button aria-label="上一张" disabled={busy || !index} onClick={() => open(index - 1)}><ChevronLeft /></button>
          <button aria-label="下一张" disabled={busy || index === page.items.length - 1} onClick={() => open(index + 1)}><ChevronRight /></button>
          <a href={photo.url} target="_blank" rel="noreferrer"><ExternalLink size={16} />查看原图</a>
          {photo.mine && <button disabled={busy} onClick={() => {
            if (confirm('从图库移除这张图片？S.EE 公开外链仍然有效，移除后可能无法重复上传。')) void change(`${api}/${photo.id}`, { method: 'DELETE' })
          }}><Trash2 size={16} />移除</button>}
        </div>
      </> : <form key={`${revision}:${category}`} onSubmit={upload}>
        <label>选择静态图片<input name="file" type="file" required accept="image/png,image/jpeg,image/webp" /></label>
        <small>JPG、PNG 或 WebP · 最大 8 MiB / 1600 万像素</small>
        {!!page?.categories.length && <div>分类
          <Choice className="ig-category" label="分类" value={uploadCategory} onChange={setUploadCategory}
            options={[{ value: '', label: '新建分类' }, ...page.categories.map(value => ({ value, label: value }))]} />
        </div>}
        {!uploadCategory && <label>新分类名称<input name="newCategory" type="text" required maxLength={32} /></label>}
        <p>图片会去除元数据并转换为 WebP 上传至 S.EE。任何人都可通过公开外链访问，移出图库也不会删除外链。请勿上传私人资料。</p>
        <label><input name="public" type="checkbox" required /> 我有权分享并同意公开此图片</label>
        <button className="ig-primary" disabled={busy || !page?.upload}>{busy ? '正在上传…' : '确认上传'}</button>
      </form>}
      {modalError && <p role="alert">{modalError}</p>}
    </dialog>
  </section>
}
