import { useEffect, useRef, useState } from 'react'
import { ChevronFirst, ChevronLast, Pause, Play, RotateCcw } from 'lucide-react'
import { Button, IconButton } from './button'
import './gallery-media.css'

export type GalleryMedia = {
  url: string | null; category: string; frame_count?: number; duration_ms?: number
  is_animated?: boolean; width?: number | null; height?: number | null
}

type MediaProps = { photo: GalleryMedia }

function animated(photo: GalleryMedia) {
  return photo.is_animated || (photo.frame_count ?? 1) > 1
}

function Still({ photo, queued, tile, frame = 0 }: MediaProps & { queued?: boolean; tile?: boolean; frame?: number }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const [drawn, setDrawn] = useState(false)
  const [failed, setFailed] = useState(false)
  if (!photo.url || failed) return <span className="gallery-missing">{failed ? '图片暂时无法加载' : '图片已清理'}</span>
  const local = photo.url.startsWith('/api/image/')
  const freeze = animated(photo) && !local
  const src = animated(photo) && local ? `${photo.url}?frame=${frame}` : photo.url
  return <>
    {!drawn && <img src={queued ? undefined : src} data-src={queued ? src : undefined} alt={photo.category}
      width={photo.width ?? undefined} height={photo.height ?? undefined}
      loading={tile ? 'lazy' : 'eager'} referrerPolicy="no-referrer" onError={() => setFailed(true)}
      onLoad={freeze ? event => {
        // drawImage uses the animation's default frame. Never read back cross-origin pixels.
        const image = event.currentTarget
        const target = canvas.current!
        target.width = image.naturalWidth
        target.height = image.naturalHeight
        target.getContext('2d')!.drawImage(image, 0, 0)
        setDrawn(true)
      } : undefined} />}
    {freeze && <canvas className="gallery-still" hidden={!drawn} ref={canvas} role="img" aria-label={photo.category} />}
  </>
}

export function GalleryTile({ photo, queued }: MediaProps & { queued?: boolean }) {
  return <>
    <Still key={photo.url} photo={photo} queued={queued} tile />
    {photo.url && animated(photo) && <span className="gallery-animated">动图</span>}
  </>
}

function Animation({ photo, url }: MediaProps & { url: string }) {
  const local = url.startsWith('/api/image/')
  const count = photo.frame_count ?? 1
  const [playing, setPlaying] = useState(false)
  const [frame, setFrame] = useState(0)
  const [replay, setReplay] = useState(0)
  const [native, setNative] = useState(!local || typeof ImageDecoder === 'undefined')
  const [decoder, setDecoder] = useState<ImageDecoder>()
  const [failed, setFailed] = useState(false)
  const canvas = useRef<HTMLCanvasElement>(null)
  const loops = useRef(0)

  // Review starts on a safe still. Only download the animation on explicit playback.
  const decode = !native && (playing || !!decoder)
  useEffect(() => {
    if (!decode) return
    const controller = new AbortController()
    let source: ImageDecoder | undefined
    async function load() {
      const response = await fetch(url, { signal: controller.signal, cache: 'no-store' })
      if (!response.ok) throw new Error('预览不可用')
      const data = await response.arrayBuffer()
      if (controller.signal.aborted) return
      source = new ImageDecoder({ type: 'image/webp', data })
      await source.tracks.ready
      if (!controller.signal.aborted) setDecoder(source)
    }
    void load().catch(() => { if (!controller.signal.aborted) setNative(true) })
    return () => { controller.abort(); source?.close() }
  }, [decode, url])

  useEffect(() => {
    if (!decoder || native) return
    let stale = false
    let timer: number | undefined
    async function draw(source: ImageDecoder) {
      const { image } = await source.decode({ frameIndex: frame })
      try {
        if (stale) return
        const target = canvas.current!
        if (target.width !== image.displayWidth) target.width = image.displayWidth
        if (target.height !== image.displayHeight) target.height = image.displayHeight
        const context = target.getContext('2d')!
        context.clearRect(0, 0, target.width, target.height)
        context.drawImage(image, 0, 0)
        if (playing) timer = window.setTimeout(() => {
          if (frame + 1 < count) setFrame(frame + 1)
          else if (loops.current++ < source.tracks.selectedTrack!.repetitionCount) setFrame(0)
          else setPlaying(false)
        }, (image.duration ?? 100000) / 1000)
      } finally { image.close() }
    }
    void draw(decoder).catch(() => { if (!stale) setNative(true) })
    return () => { stale = true; window.clearTimeout(timer) }
  }, [decoder, native, frame, count, playing, replay])

  function restart() {
    loops.current = 0
    setFrame(0)
    setReplay(n => n + 1)
    setPlaying(true)
  }
  function step(delta: number) {
    setPlaying(false)
    setFrame(frame + delta)
  }
  if (failed) return <span className="gallery-missing">动图暂时无法加载</span>
  return <>
    {native && playing ? <img key={replay} src={url} alt={photo.category} width={photo.width ?? undefined} height={photo.height ?? undefined}
      referrerPolicy="no-referrer" onError={() => setFailed(true)} />
      : decoder && !native ? <canvas ref={canvas} role="img" aria-label={photo.category} />
      : <Still key={frame} photo={photo} frame={frame} />}
    <div className="gallery-controls" role="group" aria-label="动图播放控制">
      <Button onClick={() => {
        if (playing && native) setFrame(0)
        setPlaying(!playing)
      }} title={playing && native ? '暂停并返回首帧' : undefined}>
        {playing ? <><Pause size={16} />暂停</> : <><Play size={16} />播放</>}
      </Button>
      <IconButton aria-label="重播" title="重播" onClick={restart}><RotateCcw size={17} /></IconButton>
      {local && count > 1 && <div className="gallery-frames">
        <IconButton aria-label="上一帧" title="上一帧" disabled={!frame} onClick={() => step(-1)}><ChevronFirst size={17} /></IconButton>
        <span>{native && playing ? `共 ${count} 帧` : `${frame + 1} / ${count} 帧`}</span>
        <IconButton aria-label="下一帧" title="下一帧" disabled={frame === count - 1} onClick={() => step(1)}><ChevronLast size={17} /></IconButton>
      </div>}
    </div>
  </>
}

export function GalleryPreview({ photo }: MediaProps) {
  return <div className="gallery-preview" key={photo.url}>
    {photo.url && animated(photo) ? <Animation photo={photo} url={photo.url} /> : <Still photo={photo} />}
  </div>
}
