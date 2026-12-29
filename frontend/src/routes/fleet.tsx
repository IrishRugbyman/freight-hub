import { useCallback, useEffect } from 'react'
import { createFileRoute } from '@tanstack/react-router'
import { useFleet, useFleetFacets, useFleetKPIs, type FleetSummary } from '@/lib/api'
import { hasFilters, listParams, nextSort, parseFleetSearch, type FleetSearch } from '@/lib/fleet'
import { useQueryText } from '@/lib/useQueryText'
import { FleetFilters } from './fleet/-FleetFilters'
import { FleetTable } from './fleet/-FleetTable'
import { FleetTiles } from './fleet/-FleetTiles'
import { ShipCard } from './fleet/-ShipCard'

export const Route = createFileRoute('/fleet')({
  component: FleetPage,
  validateSearch: parseFleetSearch,
})

const number = (n: number) => n.toLocaleString('en-US')

function Chips({ title, items, chosen, onChoose }: {
  title: string
  items: FleetSummary['top_flags']
  chosen: string | undefined
  onChoose: (v: string | undefined) => void
}) {
  if (items.length === 0) return null
  return (
    <span className="hidden items-center gap-1.5 md:flex">
      <span className="text-[10px] text-muted-foreground/70">{title}</span>
      {items.map((i) => (
        <button
          key={i.value}
          onClick={() => onChoose(chosen === i.value ? undefined : i.value)}
          aria-pressed={chosen === i.value}
          title={i.value}
          className={`max-w-[18ch] truncate rounded px-1.5 py-0.5 text-[10px] transition-colors ${
            chosen === i.value ? 'bg-primary/20 text-primary' : 'bg-muted/60 hover:bg-muted'
          }`}
        >
          {i.value} {number(i.count)}
        </button>
      ))}
    </span>
  )
}

function FleetPage() {
  const search = Route.useSearch()
  const navigate = Route.useNavigate()

  // A filter or an order starts again at page 1. Opening a ship adds a step to the history, so
  // Back closes it; nothing else does.
  const set = useCallback(
    (patch: Partial<FleetSearch>) =>
      void navigate({ search: (s) => ({ ...s, page: undefined, ...patch }), replace: true }),
    [navigate],
  )
  const [q, setQ] = useQueryText(search.q ?? '', useCallback((v) => set({ q: v.trim() || undefined }), [set]))
  const [owner, setOwner] = useQueryText(
    search.owner ?? '', useCallback((v) => set({ owner: v.trim() || undefined }), [set]),
  )

  const params = listParams(search)
  const { data, isPending, isError, isPlaceholderData, refetch } = useFleet(params)
  const { data: facets } = useFleetFacets(params)
  const { data: kpis } = useFleetKPIs()

  const { ship } = search
  const openShip = (imo: number) =>
    void navigate({ search: (s) => ({ ...s, ship: imo === ship ? undefined : imo }), replace: ship != null })
  const close = useCallback(() => void navigate({ search: (s) => ({ ...s, ship: undefined }), replace: true }), [navigate])
  useEffect(() => {
    if (ship == null) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [ship, close])

  const clear = () => void navigate({ search: { ship }, replace: true })
  // The tiles count every ship type, so their list starts from no other filter.
  const openTile = (filter: Pick<FleetSearch, 'risk_min' | 'ofac_only'>) =>
    void navigate({
      search: { ...filter, types: 'all', ...(filter.risk_min != null && { sort: 'risk_score', order: 'desc' as const }) },
      replace: true,
    })

  const total = data?.total ?? 0
  const page = data?.page ?? 1
  const pages = data ? Math.ceil(total / data.page_size) : 0
  const button = 'text-primary hover:underline'
  const message = isError ? (
    <>The ship list could not be loaded. <button onClick={() => void refetch()} className={button}>Try again</button></>
  ) : (
    <>
      No ship matches these filters.{' '}
      {hasFilters(search) && <button onClick={clear} className={button}>Clear filters</button>}
    </>
  )

  return (
    <div className="relative flex h-full flex-col overflow-hidden">
      {kpis && <FleetTiles kpis={kpis} onOpen={openTile} />}
      <FleetFilters
        search={search} facets={facets} q={q} onQ={setQ} owner={owner} onOwner={setOwner} set={set} onClear={clear}
      />
      {data && total > 0 && (
        <div className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-border/60 bg-muted/20 px-4 py-1.5 text-xs text-muted-foreground">
          <span className="font-medium text-foreground" title="Ships in the Equasis registry or on the OFAC list, whether or not AIS hears them now">
            {number(total)} {total === 1 ? 'ship' : 'ships'}
          </span>
          {data.summary.total_dwt != null && <span>{(data.summary.total_dwt / 1e6).toFixed(1)}M DWT</span>}
          {data.summary.avg_age_years != null && <span>average age {data.summary.avg_age_years} years</span>}
          <Chips title="Flags" items={data.summary.top_flags} chosen={search.flag} onChoose={(flag) => set({ flag })} />
          <Chips
            title="Owners" items={data.summary.top_owners.slice(0, 3)} chosen={search.owner}
            onChoose={(v) => set({ owner: v })}
          />
        </div>
      )}
      <div className="flex min-h-0 flex-1">
        <FleetTable
          rows={data?.rows ?? []} loading={isPending} stale={isPlaceholderData} search={search} message={message}
          onSort={(col) => set(nextSort(search, col))} onOpen={openShip}
        />
        {ship != null && (
          <ShipCard key={ship} imo={ship} onClose={close} onOwner={(v) => void navigate({ search: { owner: v, types: 'all', ship } })} />
        )}
      </div>
      {pages > 1 && (
        <div className="flex shrink-0 items-center justify-between border-t border-border px-4 py-2 text-xs text-muted-foreground">
          <span>Page {page} of {pages}</span>
          <div className="flex gap-2">
            {([['Previous', page - 1], ['Next', page + 1]] as const).map(([label, to]) => (
              <button
                key={label}
                disabled={to < 1 || to > pages}
                onClick={() => set({ page: to })}
                className="rounded border border-border px-2.5 py-1 hover:text-foreground disabled:opacity-40"
              >
                {label}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
