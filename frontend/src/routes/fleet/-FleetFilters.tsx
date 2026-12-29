import { useEffect, useState, type ReactNode } from 'react'
import { Download, SlidersHorizontal } from 'lucide-react'
import { fleetExportUrl, type FleetFacetItem, type FleetFacets } from '@/lib/api'
import { DEFAULT_TYPES, hasFilters, hiddenFilterCount, listParams, type FleetSearch } from '@/lib/fleet'
import { cn } from '@/lib/utils'

const FIELD =
  'h-8 min-w-0 rounded border border-border bg-muted px-2 text-xs placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-primary md:h-7'

type Set = (patch: Partial<FleetSearch>) => void

function Menu({ label, all, value, onChange, children, className }: {
  label: string
  /** The entry that switches the filter off. */
  all?: string
  value: string | number | undefined
  onChange: (v: string | undefined) => void
  children: ReactNode
  className?: string
}) {
  return (
    <select
      aria-label={label}
      className={cn(FIELD, value != null && all != null && 'border-primary/50 text-primary', className)}
      value={value ?? ''}
      onChange={(e) => onChange(e.target.value || undefined)}
    >
      {all != null && <option value="">{all}</option>}
      {children}
    </select>
  )
}

/** Options with their counts. A chosen value stays in the menu even when nothing matches it now. */
function Counted({ items, value }: { items: FleetFacetItem[] | undefined; value: string | undefined }) {
  const missing = value != null && !items?.some((i) => i.value === value)
  return (
    <>
      {missing && <option value={value}>{value}</option>}
      {items?.map((i) => (
        <option key={i.value} value={i.value}>{i.value} ({i.count.toLocaleString('en-US')})</option>
      ))}
    </>
  )
}

/** A number typed freely, applied on Enter or when leaving the field. */
function NumberField({ label, value, onChange }: {
  label: string
  value: number | undefined
  onChange: (v: number | undefined) => void
}) {
  const [draft, setDraft] = useState(value?.toString() ?? '')
  useEffect(() => setDraft(value?.toString() ?? ''), [value])
  const apply = () => {
    const digits = draft.replace(/\D/g, '')
    const next = digits ? Number(digits) : undefined
    setDraft(digits)
    if (next !== value) onChange(next)
  }
  return (
    <input
      aria-label={label}
      placeholder={label.endsWith('from') ? 'from' : 'to'}
      inputMode="numeric"
      className={cn(FIELD, 'w-20 tabular-nums', value != null && 'border-primary/50 text-primary')}
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={apply}
      onKeyDown={(e) => e.key === 'Enter' && apply()}
    />
  )
}

function Range({ name, children }: { name: string; children: ReactNode }) {
  return (
    <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
      {name}
      {children}
    </span>
  )
}

function Check({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: true | undefined) => void }) {
  return (
    <label className="flex h-8 cursor-pointer items-center gap-1.5 text-xs text-muted-foreground md:h-7">
      <input
        type="checkbox" className="accent-primary" checked={checked}
        onChange={(e) => onChange(e.target.checked || undefined)}
      />
      {label}
    </label>
  )
}

export function FleetFilters({ search, facets, q, onQ, owner, onOwner, set, onClear }: {
  search: FleetSearch
  facets: FleetFacets | undefined
  q: string
  onQ: (v: string) => void
  owner: string
  onOwner: (v: string) => void
  set: Set
  onClear: () => void
}) {
  const [open, setOpen] = useState(false)
  // Both counts are in the page and CSS shows the one for the screen: no resize listener.
  const badge = (n: number, className: string) =>
    n > 0 && <span className={cn('rounded-full bg-primary/20 px-1.5 text-[10px] font-semibold text-primary', className)}>{n}</span>
  const flags = facets && [...facets.flags].sort((a, b) => a.value.localeCompare(b.value))

  return (
    <div className="shrink-0 border-b border-border bg-background px-4 py-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <input
          type="search" aria-label="Search by name, IMO or MMSI" placeholder="Name, IMO, MMSI..."
          className={cn(FIELD, 'flex-1 md:w-48 md:flex-none')} value={q} onChange={(e) => onQ(e.target.value)}
        />
        <button
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          aria-controls="fleet-filters"
          className={cn(
            'flex h-8 items-center gap-1.5 rounded border border-border px-2.5 text-xs hover:text-foreground md:order-1 md:h-7',
            open ? 'text-foreground' : 'text-muted-foreground',
          )}
        >
          <SlidersHorizontal size={12} />
          <span className="md:hidden">Filters</span>
          <span className="hidden md:inline">More filters</span>
          {badge(hiddenFilterCount(search, true), 'md:hidden')}
          {badge(hiddenFilterCount(search, false), 'hidden md:inline')}
        </button>
        {hasFilters(search) && (
          <button
            onClick={onClear}
            className="h-8 rounded border border-border px-2.5 text-xs text-muted-foreground hover:text-foreground md:order-1 md:h-7"
          >
            Clear
          </button>
        )}

        {/* `contents`: on a desktop these sit in the bar, on a phone behind the button. */}
        <div className={cn(open ? 'flex w-full flex-wrap gap-2' : 'hidden', 'md:contents')}>
          <input
            type="search" aria-label="Owner" placeholder="Owner..."
            className={cn(FIELD, 'w-36')} value={owner} onChange={(e) => onOwner(e.target.value)}
          />
          <Menu
            label="Ship type" value={search.types ?? DEFAULT_TYPES}
            onChange={(v) => set({ types: v === DEFAULT_TYPES ? undefined : v })}
          >
            <option value={DEFAULT_TYPES}>Tankers + bulk</option>
            <option value="tanker">Tankers only</option>
            <option value="bulk">Bulk carriers only</option>
            <option value="all">All ship types</option>
          </Menu>
          <Menu label="Flag" all="All flags" value={search.flag} onChange={(flag) => set({ flag })} className="w-40">
            <Counted items={flags} value={search.flag} />
          </Menu>
          <Menu
            label="Risk score" all="Any risk score" value={search.risk_min}
            onChange={(v) => set(v ? { risk_min: Number(v), sort: 'risk_score', order: 'desc' } : { risk_min: undefined })}
          >
            <option value="25">≥ 25 (elevated)</option>
            <option value="50">≥ 50 (high)</option>
            <option value="75">≥ 75 (critical)</option>
          </Menu>
          <Check label="Live only" checked={!!search.live_only} onChange={(live_only) => set({ live_only })} />
          <Check label="OFAC only" checked={!!search.ofac_only} onChange={(ofac_only) => set({ ofac_only })} />
        </div>

        <a
          href={fleetExportUrl(listParams(search))} download="fleet.csv"
          className="ml-auto hidden h-7 items-center gap-1.5 rounded border border-border px-2.5 text-xs text-muted-foreground hover:text-foreground md:order-2 md:flex"
        >
          <Download size={12} /> CSV
        </a>
      </div>

      <div id="fleet-filters" className={cn('mt-2 flex-wrap items-center gap-2', open ? 'flex' : 'hidden')}>
        <Range name="DWT">
          <NumberField label="DWT from" value={search.dwt_min} onChange={(dwt_min) => set({ dwt_min })} />
          <NumberField label="DWT to" value={search.dwt_max} onChange={(dwt_max) => set({ dwt_max })} />
        </Range>
        <Range name="Built">
          <NumberField label="Built from" value={search.built_min} onChange={(built_min) => set({ built_min })} />
          <NumberField label="Built to" value={search.built_max} onChange={(built_max) => set({ built_max })} />
        </Range>
        <Menu label="Class society" all="Any class society" value={search.class_society} onChange={(class_society) => set({ class_society })} className="w-44">
          <Counted items={facets?.class_societies} value={search.class_society} />
        </Menu>
        <Menu label="P&I insurer" all="Any insurer (P&I)" value={search.pi_club} onChange={(pi_club) => set({ pi_club })} className="w-44">
          <Counted items={facets?.pi_clubs} value={search.pi_club} />
        </Menu>
        <Menu label="Paris MOU" all="Paris MOU" value={search.paris_mou} onChange={(paris_mou) => set({ paris_mou })}>
          <Counted items={facets?.paris_mou} value={search.paris_mou} />
        </Menu>
        <Menu label="Tokyo MOU" all="Tokyo MOU" value={search.tokyo_mou} onChange={(tokyo_mou) => set({ tokyo_mou })}>
          <Counted items={facets?.tokyo_mou} value={search.tokyo_mou} />
        </Menu>
        <Menu
          label="Detention rate" all="Any detention rate" value={search.detention_min}
          onChange={(v) => set({ detention_min: v ? Number(v) : undefined })}
        >
          {[5, 10, 15, 20].map((n) => <option key={n} value={n}>Detained ≥ {n}%</option>)}
        </Menu>
        <a
          href={fleetExportUrl(listParams(search))} download="fleet.csv"
          className="flex h-8 items-center gap-1.5 rounded border border-border px-2.5 text-xs text-muted-foreground md:hidden"
        >
          <Download size={12} /> CSV
        </a>
      </div>
    </div>
  )
}
