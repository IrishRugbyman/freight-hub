import { useEffect, useRef, type ReactNode } from 'react'
import { ArrowDown, ArrowUp, ArrowUpDown } from 'lucide-react'
import type { FleetRow } from '@/lib/api'
import { currentSort, heardLabel, typeLabel, type FleetSearch } from '@/lib/fleet'
import { regionLabel, regionShort } from '@/lib/regions'
import { detentionClass, RISK_TEXT, riskScoreClass } from '@/lib/status'
import { formatUtc } from '@/lib/time'
import { SkeletonTableRows } from '@/components/ui/skeleton'
import { cn } from '@/lib/utils'

// MoU flag color maps onto the shared severity ramp: White=clean, Grey=elevated, Black=critical.
const MOU_COLORS: Record<string, string> = {
  White: RISK_TEXT.low,
  Grey: RISK_TEXT.elevated,
  Black: RISK_TEXT.critical,
}
export const mouColor = (v?: string | null) => MOU_COLORS[v ?? ''] ?? 'text-muted-foreground'

const NONE = <span className="text-muted-foreground/50">-</span>

interface Column {
  key: string
  label: string
  className?: string
  title?: (r: FleetRow) => string | undefined
  cell: (r: FleetRow) => ReactNode
}

const COLUMNS: Column[] = [
  { key: 'flag', label: 'Flag', cell: (r) => r.flag },
  {
    key: 'ship_type', label: 'Type', className: 'max-w-[20ch] truncate text-muted-foreground',
    title: (r) => typeLabel(r) ?? undefined, cell: typeLabel,
  },
  { key: 'year_built', label: 'Built', className: 'font-mono', cell: (r) => r.year_built },
  { key: 'dwt', label: 'DWT', className: 'font-mono', cell: (r) => r.dwt?.toLocaleString('en-US') },
  { key: 'owner', label: 'Owner', className: 'max-w-[18ch] truncate', title: (r) => r.owner ?? undefined, cell: (r) => r.owner },
  {
    key: 'class_society', label: 'Class', className: 'max-w-[14ch] truncate text-muted-foreground',
    title: (r) => r.class_society ?? undefined, cell: (r) => r.class_society,
  },
  {
    key: 'pi_club', label: 'P&I', className: 'max-w-[14ch] truncate text-muted-foreground',
    title: (r) => r.pi_club ?? undefined, cell: (r) => r.pi_club,
  },
  {
    key: 'detention_rate_pct', label: 'Detention', className: 'font-mono',
    cell: (r) => r.detention_rate_pct != null && (
      <span className={detentionClass(r.detention_rate_pct)}>{r.detention_rate_pct}%</span>
    ),
  },
  { key: 'paris_mou', label: 'Paris', cell: (r) => r.paris_mou && <span className={mouColor(r.paris_mou)}>{r.paris_mou}</span> },
  { key: 'tokyo_mou', label: 'Tokyo', cell: (r) => r.tokyo_mou && <span className={mouColor(r.tokyo_mou)}>{r.tokyo_mou}</span> },
  { key: 'segment', label: 'Segment', className: 'text-muted-foreground', cell: (r) => r.segment },
  {
    key: 'region', label: 'Region', className: 'text-muted-foreground',
    title: (r) => regionLabel(r.region) || undefined, cell: (r) => regionShort(r.region),
  },
]

const OfacBadge = () => (
  <span className="rounded border border-red-500/50 bg-red-500/15 px-1 py-px text-[9px] font-bold text-red-300">OFAC</span>
)

function Risk({ row }: { row: FleetRow }) {
  if (row.risk_score == null) return NONE
  return (
    <span className="inline-flex items-center gap-1 whitespace-nowrap" title={row.risk_indicators?.join('\n')}>
      <span className={`font-mono ${riskScoreClass(row.risk_score)}`}>{row.risk_score}</span>
      {row.ofac_sanctioned && <OfacBadge />}
    </span>
  )
}

function Heard({ row }: { row: FleetRow }) {
  return (
    <span
      title={row.last_heard ? `Last heard on AIS ${formatUtc(row.last_heard, { withTime: row.live })}` : undefined}
      className={cn(
        'whitespace-nowrap text-[10px]',
        row.live ? 'rounded bg-emerald-500/10 px-1.5 py-0.5 text-emerald-400' : 'text-muted-foreground',
      )}
    >
      {heardLabel(row)}
    </span>
  )
}

function Header({ col, label, search, onSort, className }: {
  col: string
  label: string
  search: FleetSearch
  onSort: (col: string) => void
  className?: string
}) {
  const { sort, order } = currentSort(search)
  const on = sort === col
  const Icon = !on ? ArrowUpDown : order === 'desc' ? ArrowDown : ArrowUp
  return (
    <th
      aria-sort={on ? (order === 'desc' ? 'descending' : 'ascending') : undefined}
      className={cn('whitespace-nowrap p-0 text-left font-medium', className)}
    >
      <button
        onClick={() => onSort(col)}
        className="flex w-full items-center gap-1 px-2.5 py-2 text-[10px] uppercase tracking-wide hover:text-foreground"
      >
        {label}
        <Icon size={11} className={on ? 'text-primary' : 'text-muted-foreground/50'} />
      </button>
    </th>
  )
}

/** The list. A click anywhere on a row opens the ship; its name is the button for the keyboard. */
export function FleetTable({ rows, loading, stale, search, message, onSort, onOpen }: {
  rows: FleetRow[]
  loading: boolean
  /** The rows answer the previous filters; the new ones are on their way. */
  stale: boolean
  search: FleetSearch
  message: ReactNode
  onSort: (col: string) => void
  onOpen: (imo: number) => void
}) {
  const box = useRef<HTMLDivElement>(null)
  const first = rows[0]?.imo
  const { sort, order } = currentSort(search)
  // Another page or order starts at the top, once its rows are there.
  useEffect(() => { box.current?.scrollTo({ top: 0 }) }, [first, search.page, sort, order])

  const sticky = 'sticky left-0 bg-background'
  return (
    <div ref={box} aria-busy={loading || stale} className="min-h-0 min-w-0 flex-1 overflow-auto">
      <table className="w-full min-w-[1080px] text-xs">
        <thead className="sticky top-0 z-10 border-b border-border bg-background text-muted-foreground">
          <tr>
            <Header col="ship_name" label="Ship" search={search} onSort={onSort} className={sticky} />
            <Header col="risk_score" label="Risk" search={search} onSort={onSort} />
            <Header col="last_heard" label="Last heard" search={search} onSort={onSort} />
            {COLUMNS.map((c) => (
              <Header key={c.key} col={c.key} label={c.label} search={search} onSort={onSort} />
            ))}
          </tr>
        </thead>
        <tbody className={cn('transition-opacity', stale && 'opacity-50')}>
          {loading && <SkeletonTableRows rows={14} cols={COLUMNS.length + 3} />}
          {!loading && rows.length === 0 && (
            <tr>
              <td colSpan={COLUMNS.length + 3} className="py-8">
                {/* As wide as the screen, not as the table: a phone would show an empty box. */}
                <div className="sticky left-0 w-[min(100vw,48rem)] px-4 text-muted-foreground">{message}</div>
              </td>
            </tr>
          )}
          {!loading && rows.map((row) => {
            const open = search.ship === row.imo
            return (
              <tr
                key={row.imo}
                onClick={() => onOpen(row.imo)}
                className={cn('group cursor-pointer border-b border-border/40', open ? 'bg-primary/10' : 'hover:bg-muted/40')}
              >
                <td className={cn(sticky, 'px-2.5 py-1.5 md:static md:bg-transparent')}>
                  <button
                    aria-expanded={open}
                    className={cn('block max-w-[9.5rem] truncate text-left font-medium hover:text-primary md:max-w-[14rem]', open && 'text-primary')}
                  >
                    {row.ship_name ?? 'Name unknown'}
                  </button>
                  <span className="font-mono text-[10px] text-muted-foreground">{row.imo}</span>
                </td>
                <td className="px-2.5 py-1.5"><Risk row={row} /></td>
                <td className="px-2.5 py-1.5"><Heard row={row} /></td>
                {COLUMNS.map((c) => (
                  <td key={c.key} title={c.title?.(row)} className={cn('whitespace-nowrap px-2.5 py-1.5', c.className)}>
                    {c.cell(row) || NONE}
                  </td>
                ))}
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
