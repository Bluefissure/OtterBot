import { ChevronLeft, ChevronRight } from 'lucide-react'
import { Button } from './button'
import './pagination.css'

type PaginationProps = {
  label: string
  page: number
  pages: number
  onChange: (page: number) => void
  disabled?: boolean
  className?: string
}

export function Pagination({ label, page, pages, onChange, disabled, className }: PaginationProps) {
  return <nav data-slot="pagination" aria-label={label} className={className}>
    <Button variant="ghost" disabled={disabled || page <= 1} onClick={() => onChange(page - 1)}>
      <ChevronLeft size={16} aria-hidden="true"/>上一页
    </Button>
    <span aria-live="polite" aria-atomic="true">{page} / {pages}</span>
    <Button variant="ghost" disabled={disabled || page >= pages} onClick={() => onChange(page + 1)}>
      下一页<ChevronRight size={16} aria-hidden="true"/>
    </Button>
  </nav>
}
