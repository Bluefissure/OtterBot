import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from 'react'
import { Camera, ChevronLeft, ChevronRight, Clock, ExternalLink, Images, RefreshCw, Shuffle, Trash2, Upload, X } from 'lucide-react'
import { LoginRequired } from '../components/login-required'
import { Button, IconButton } from '../components/ui/button'
import { Checkbox } from '../components/ui/checkbox'
import { useConfirm } from '../components/ui/confirm'
import { Input } from '../components/ui/field'
import { SearchField } from '../components/ui/search-field'
import { ToggleGroup } from '../components/ui/toggle-group'
import './image.css'

type Photo = { id: number; category: string; url: string; mine: boolean; can_delete: boolean; width?: number | null; height?: number | null }
const sorts = ['random', 'latest'] as const
type Sort = typeof sorts[number]
type Cursor = string | number
type Page = { items: Photo[]; next: Cursor | null; upload: boolean }
const api = '/api/image'

async function failure(response: Response) {
  const body = await response.json().catch(() => null)
  return typeof body?.detail === 'string' ? body.detail : `图库暂时无法访问（${response.status}）`
}

function Picture({ photo, queued }: { photo: Photo; queued?: boolean }) {
  const [failed, setFailed] = useState(false)
  return failed ? <span className="ig-broken">外链图片暂不可用</span> :
    <img src={queued ? undefined : photo.url} alt={photo.category} loading="lazy" referrerPolicy="no-referrer" onError={() => setFailed(true)} />
}

function PhotoGrid({ items, open }: { items: Photo[]; open: (index: number) => void }) {
  const grid = useRef<HTMLDivElement>(null)
  const frontier = useRef<HTMLDivElement>(null)
  const syncItems = useRef<(items: Photo[]) => void>(null)

  useLayoutEffect(() => {
    const root = grid.current!
    const placed = new Map<HTMLElement, number>()
    let photos: Photo[] = []
    let next = 0
    let near = false
    let width = 0, gap = 0, cardWidth = 0
    let heights: number[] = []

    function place(card: HTMLElement, ratio: number) {
      const column = heights.indexOf(Math.min(...heights))
      const height = ratio ? Math.max(95, cardWidth * ratio) : 138
      card.style.left = `${column * (cardWidth + gap)}px`
      card.style.top = `${heights[column]}px`
      card.style.height = `${height}px`
      card.style.visibility = 'visible'
      heights[column] += height + gap
      placed.set(card, ratio)
    }

    function fill() {
      if (!heights.length) return
      while (next < photos.length) {
        const { width: w, height: h, url } = photos[next]
        const ratio = w && h && w > 0 && h > 0 ? h / w : 0
        // Only unknowns consume slots. Let native lazy loading pace the frontier.
        if (!ratio && (!near || next - placed.size >= heights.length)) break
        const card = root.children[next++] as HTMLElement
        if (ratio) place(card, ratio)
        card.querySelector('img')!.src = url
      }
      root.style.height = `${Math.max(95, Math.max(...heights) - gap)}px`
      root.style.setProperty('--frontier', `${Math.min(...heights)}px`)
    }

    // Only reveal a card once its slot is final. A slow image never holds up its peers.
    function settle(event: Event) {
      const image = event.target as HTMLImageElement
      const card = image.parentElement!
      if (placed.has(card)) return
      place(card, image.naturalWidth ? image.naturalHeight / image.naturalWidth : 0)
      fill()
    }

    const proximity = new IntersectionObserver(([entry]) => {
      near = entry.isIntersecting
      if (near) fill()
    }, { rootMargin: '400px 0px' })
    function reflow() {
      heights.fill(0)
      placed.forEach((ratio, card) => place(card, ratio))
    }
    const observer = new ResizeObserver(([entry]) => {
      if (width === entry.contentRect.width) return
      width = entry.contentRect.width
      gap = parseFloat(getComputedStyle(root).columnGap)
      const count = Math.max(2, Math.floor((width + gap) / (260 + gap)))
      cardWidth = (width - gap * (count - 1)) / count
      root.style.setProperty('--card-width', `${cardWidth}px`)
      heights = Array(count)
      reflow()
      fill()
    })
    observer.observe(frontier.current!)
    proximity.observe(frontier.current!)
    root.addEventListener('load', settle, true)
    root.addEventListener('error', settle, true)
    syncItems.current = items => {
      // Only placed cards can be opened and removed. Keep pending loads in their slots.
      if (items.length < photos.length) {
        for (const card of placed.keys()) {
          if (card.parentElement !== root) {
            placed.delete(card)
            next--
          }
        }
        reflow()
      }
      photos = items
      fill()
    }
    return () => {
      proximity.disconnect()
      observer.disconnect()
      root.removeEventListener('load', settle, true)
      root.removeEventListener('error', settle, true)
    }
  }, [])
  useLayoutEffect(() => { syncItems.current!(items) }, [items])

  return <div className="ig-grid" ref={grid}>
    {items.map((item, i) => <button key={item.id} type="button" onClick={() => open(i)}>
      <Picture photo={item} queued /><span>{item.category}</span>
    </button>)}
    <div ref={frontier} className="ig-frontier" />
  </div>
}

function RemovePhoto({ photo, busy, remove }: { photo: Photo; busy: boolean; remove: () => void }) {
  const [confirm, confirmation] = useConfirm()
  async function ask() {
    if (await confirm({
      title: '从本站图库移除这张图片？',
      description: '所有人都将无法在图库中看到它，图床原图不会被删除。',
      action: '移除',
    })) remove()
  }
  return <>
    <Button variant="destructive" disabled={busy} onClick={ask}>
      <Trash2 size={16} />{photo.mine ? '移除' : '管理员移除'}
    </Button>
    {confirmation}
  </>
}

export default function ImageGallery() {
  const [page, setPage] = useState<Page>()
  const [sort, setSort] = useState<Sort>('random')
  const [mine, setMine] = useState(false)
  const [term, setTerm] = useState('')
  const [exact, setExact] = useState(false)
  const [draft, setDraft] = useState('')
  const category = exact ? term : ''
  const keyword = exact ? '' : term
  const [revision, reload] = useState(0)
  const [cursor, setCursor] = useState<Cursor>()
  const request = useRef<AbortController>(null)
  const [loading, setLoading] = useState(false)
  const [locked, setLocked] = useState(false)
  const [error, setError] = useState('')
  const [modalError, setModalError] = useState('')
  const [busy, setBusy] = useState(false)
  const [index, setIndex] = useState<number | null>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const photo = index === null ? undefined : page?.items[index]
  const idle = revision === 0
  const canUpload = idle || page?.upload

  function reset() {
    request.current?.abort()
    setPage(undefined)
    setCursor(undefined)
    setIndex(null)
    setError('')
    setLoading(true)
    reload(n => n + 1)
  }
  function chooseSort(value: Sort) {
    if (value === sort) return
    setSort(value)
    if (!idle) reset()
  }
  function lock() {
    request.current?.abort()
    dialog.current?.close()
    setLocked(true)
    setPage(undefined)
    setCursor(undefined)
    setIndex(null)
    setTerm('')
    setDraft('')
    setError('')
    setModalError('')
  }
  useEffect(() => {
    if (locked || revision === 0) return
    const controller = new AbortController()
    request.current = controller
    const params = new URLSearchParams({ category, mine: String(mine) })
    if (keyword) params.set('keyword', keyword)
    if (sort === 'random') params.set('sort', 'random')
    if (cursor !== undefined) params.set(sort === 'random' ? 'cursor' : 'before', String(cursor))
    setLoading(true)
    setError('')
    async function load() {
      try {
        const response = await fetch(`${api}?${params}`, { cache: 'no-store', signal: controller.signal })
        if (controller.signal.aborted) return
        if (response.status === 401) return lock()
        if (!response.ok) throw new Error(await failure(response))
        const { items, next, upload }: Page = await response.json()
        if (controller.signal.aborted) return
        if (next !== null && (typeof next !== (sort === 'random' ? 'string' : 'number') || next === cursor)) {
          throw new Error('分页信息无效，请刷新图库。')
        }
        setPage(old => ({
          items: cursor !== undefined && old ? old.items.concat(items) : items, next, upload,
        }))
      } catch (e) {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : '加载失败')
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }
    void load()
    return () => controller.abort()
  }, [category, keyword, mine, sort, cursor, revision, locked])

  function search(value: string, matchExactly = exact, submitted = false) {
    setDraft(value)
    setExact(matchExactly)
    if (!submitted && value === term && (!term || matchExactly === exact)) return
    setTerm(value)
    reset()
  }

  function open(i: number | null) {
    setIndex(i)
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
      if (options.method === 'DELETE' && page && index !== null) {
        const items = page.items.slice()
        items.splice(index, 1)
        setPage({ ...page, items })
        if (items.length) setIndex(Math.min(index, items.length - 1))
        else dialog.current?.close()
        return
      }
      dialog.current?.close()
      setMine(true)
      setTerm('')
      setDraft('')
      setExact(false)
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
    const name = form.get('category')?.toString().trim()
    if (!name) return setModalError('请输入分类名称。')
    const params = new URLSearchParams({ category: name, public_consent: String(form.has('public')) })
    void change(`${api}?${params}`, { method: 'POST', body: file })
  }

  if (locked) return <LoginRequired returnTo="/image/" />
  return <section className="wrap panel ig">
    <div className="ig-toolbar">
      <h2><Images size={20} />水獭相册</h2>
      <Button aria-pressed={mine} onClick={() => { setMine(!mine); reset() }}>我的上传</Button>
      {canUpload && <Button variant="primary" onClick={() => open(null)}><Upload size={16} />上传图片</Button>}
    </div>
    <form className="ig-search" role="search" onSubmit={event => { event.preventDefault(); search(draft.trim(), exact, true) }}>
      <div className="ig-order">
        <ToggleGroup label="图片排序" options={sorts} value={sort} onChange={chooseSort}>
          {value => value === 'random' ? <><Shuffle size={16} />随机</> : <><Clock size={16} />最新</>}
        </ToggleGroup>
        <Button variant="ghost" title={sort === 'random' ? '换一轮随机图片' : '刷新最新图片'}
          onClick={idle ? () => search(draft.trim(), exact, true) : reset}>
          <RefreshCw size={16} />刷新
        </Button>
      </div>
      <SearchField label="按分类关键词搜索图片" placeholder={exact ? '输入完整分类名称' : '输入分类关键词'}
        inputProps={{ type: 'search', maxLength: 32 }} value={draft} onClear={() => search('', false)}
        onChange={value => {
          if (!value && term) search('')
          else setDraft(value)
        }} />
      <Checkbox checked={exact} onChange={e => idle ? setExact(e.target.checked) : search(draft.trim(), e.target.checked)}>精确分类</Checkbox>
      <Button type="submit" variant="primary">搜索</Button>
    </form>
    {page && <>
      {term && <p role="status">{exact ? '精确分类' : '搜索结果'}：{term}</p>}
      {page.items.length ? <PhotoGrid items={page.items} open={open} /> :
        <div className="ig-empty"><Camera size={42} /><p>{term ? '没有匹配的图片' : mine ? '还没有符合条件的上传' : '这里还没有图片'}</p></div>}
    </>}
    <div className="ig-foot" role="status">{idle ? '点击搜索查看图片，关键词可留空。' : loading ? '正在加载…' : error ? <>
      <span>{error}</span><Button onClick={() => reload(n => n + 1)}>重试</Button>
    </> : page && page.next !== null ? <Button onClick={() => setCursor(page.next!)}>加载更多</Button> : !!page?.items.length && '已全部加载'}</div>
    <dialog className="ig-dialog" ref={dialog} aria-label={photo ? '图片预览' : '上传图片'} onCancel={e => { if (busy) e.preventDefault() }}
      onClose={event => {
        if (event.target !== event.currentTarget) return
        setIndex(null)
        event.currentTarget.querySelector('form')?.reset()
      }}>
      <div className="ig-toolbar">
        <h2>{photo?.category || '上传图片'}</h2>
        <IconButton disabled={busy} aria-label="关闭" onClick={() => dialog.current?.close()}><X size={18} /></IconButton>
      </div>
      {photo && index !== null && page ? <>
        <Picture key={photo.id} photo={photo} />
        <div className="ig-actions">
          <div className="ig-step">
            <IconButton aria-label="上一张" disabled={busy || !index} onClick={() => open(index - 1)}><ChevronLeft size={18} /></IconButton>
            <IconButton aria-label="下一张" disabled={busy || index === page.items.length - 1} onClick={() => open(index + 1)}><ChevronRight size={18} /></IconButton>
          </div>
          <Button disabled={busy} onClick={() => {
            dialog.current?.close()
            search(photo.category, true)
          }}>查看同分类</Button>
          <a className="ig-original" href={photo.url} target="_blank" rel="noreferrer"><ExternalLink size={16} />查看原图</a>
          {photo.can_delete && <RemovePhoto key={photo.id} photo={photo} busy={busy || loading}
            remove={() => void change(`${api}/${photo.id}`, { method: 'DELETE' })} />}
        </div>
      </> : <form className="ig-upload" key={`${revision}:${category}`} onSubmit={upload}>
        <label>选择静态图片<Input name="file" type="file" required accept="image/png,image/jpeg,image/webp" aria-describedby="ig-formats" /></label>
        <small id="ig-formats">JPG、PNG 或 WebP · 最大 8 MiB / 1600 万像素</small>
        <label>分类名称<Input name="category" type="text" required maxLength={32} defaultValue={category}
          placeholder="输入已有分类或新建分类" /></label>
        <p id="ig-privacy">图片会去除元数据并转换为 WebP 上传至 S.EE。任何人都可通过公开外链访问，移出图库也不会删除外链。请勿上传私人资料。</p>
        <Checkbox name="public" required aria-describedby="ig-privacy">我有权分享并同意公开此图片</Checkbox>
        <Button type="submit" variant="primary" disabled={busy || !canUpload}>{busy ? '正在上传…' : '确认上传'}</Button>
      </form>}
      {modalError && <p role="alert">{modalError}</p>}
    </dialog>
  </section>
}
