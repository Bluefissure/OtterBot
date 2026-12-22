export type Quest = { id: number; name: string; wiki?: string; main: boolean; retired?: boolean; pre: number[]; next: number[] }
export type Direction = 'both' | 'pre' | 'next'

export function indexQuests(rows: Omit<Quest, 'next'>[]) {
  const byId = new Map<number, Quest>()
  for (const row of rows) byId.set(row.id, { ...row, next: [] })
  for (const row of rows) for (const id of row.pre) byId.get(id)!.next.push(row.id)
  return byId
}

export function layout(byId: Map<number, Quest>, root: Quest, depth: number, direction: Direction) {
  const seen = new Set([root.id])
  const columns = new Map<number, Quest[]>([[0, [root]]])
  for (const side of ['pre', 'next'] as const) {
    if (direction !== 'both' && side !== direction) continue
    let layer = [root]
    for (let step = 1; step <= depth && layer.length; step++) {
      const next: Quest[] = []
      for (const quest of layer) for (const id of quest[side]) {
        if (seen.has(id)) continue
        seen.add(id)
        next.push(byId.get(id)!)
      }
      if (next.length) columns.set(side === 'pre' ? -step : step, next)
      layer = next
    }
  }
  const nodes = new Map<number, { x: number; y: number; quest: Quest }>()
  const height = Math.max(...Array.from(columns.values(), list => list.length)) * 92 + 28
  const start = Math.min(...columns.keys())
  for (const [col, list] of columns) list.forEach((quest, i) => {
    nodes.set(quest.id, { quest, x: 20 + (col - start) * 254, y: height / 2 - 36 + (i - (list.length - 1) / 2) * 92 })
  })
  return { nodes, width: columns.size * 254 - 14, height }
}
