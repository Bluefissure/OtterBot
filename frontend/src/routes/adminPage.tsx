import { useEffect, useState } from 'react'

export const date = (value: string) => new Date(value).toLocaleString('zh-CN')

type PagerProps = { page: number; more: boolean; go: (page: number) => void }
export function Pager({ page, more, go }: PagerProps) {
  if (page === 1 && !more) return null
  return <div className="admin-row admin-pages">
    <button disabled={page === 1} onClick={() => go(page - 1)}>上一页</button>
    第 {page} 页<button disabled={!more} onClick={() => go(page + 1)}>下一页</button>
  </div>
}

export function usePage<T>(url: string, deny: (status: number) => void) {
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
