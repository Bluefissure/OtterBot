export type Quest = { id: number; name: string; wiki: string; main: boolean; retired: boolean }
export type Direction = 'both' | 'pre' | 'next'
type Node = Quest & { column: number; next: number[]; tooltip: string[]; icons: string[]; prerequisites: string[] }
type Progress = { id: number; name: string; version: string; remaining: number; percentage: number }
export type Graph = { nodes: Node[]; pre_count: number; next_count: number; progress?: Progress | null }

export function layout(rows: Node[]) {
  const columns = new Map<number, Node[]>()
  for (const quest of rows) {
    const column = columns.get(quest.column)
    if (column) column.push(quest)
    else columns.set(quest.column, [quest])
  }
  const nodes = new Map<number, { x: number; y: number; quest: Node }>()
  const height = Math.max(...Array.from(columns.values(), list => list.length)) * 92 + 28
  const start = Math.min(...columns.keys())
  for (const [col, list] of columns) list.forEach((quest, i) => {
    nodes.set(quest.id, { quest, x: 20 + (col - start) * 254, y: height / 2 - 36 + (i - (list.length - 1) / 2) * 92 })
  })
  return { nodes, width: columns.size * 254 - 14, height }
}
