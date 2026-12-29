import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react'
import { createFileRoute } from '@tanstack/react-router'
import { usePipelines, type PipelineSegment } from '@/lib/api'
import { SkeletonListRows } from '@/components/ui/skeleton'
import {
  countStages, filterPipelines, findPipeline, parsePipelineSearch, type CommodityFilter, type PipelineSearch, type StateFilter,
} from '@/lib/pipelines'
import { pipelineStatusNote } from '@/lib/pipelineStatus'
import { PipelineCard } from './pipelines/-PipelineCard'
import { EventTimeline, PipelineList } from './pipelines/-PipelineLists'
import { PipelineMap } from './pipelines/-PipelineMap'
import 'leaflet/dist/leaflet.css'

export const Route = createFileRoute('/pipelines')({
  component: PipelinesPage,
  validateSearch: parsePipelineSearch,
})

const NONE: PipelineSegment[] = []

function Toggle<T extends string>({ label, options, value, onChange }: {
  label: string
  options: readonly { value: T; label: string }[]
  value: T
  onChange: (v: T) => void
}) {
  return (
    <div role="group" aria-label={label} className="flex w-fit max-w-full overflow-x-auto rounded border border-border text-xs">
      {options.map((o) => (
        <button
          key={o.value}
          onClick={() => onChange(o.value)}
          aria-pressed={value === o.value}
          className={`shrink-0 whitespace-nowrap px-1.5 py-1 transition-colors sm:px-2.5 ${
            value === o.value ? 'bg-primary/20 font-medium text-primary' : 'text-muted-foreground hover:bg-muted/40'
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  )
}

const COMMODITIES = [
  { value: 'all', label: 'All' }, { value: 'oil', label: 'Oil' }, { value: 'gas', label: 'Gas' },
] as const
const STATES = [
  { value: 'all', label: 'All' }, { value: 'disrupted', label: 'Disrupted' }, { value: 'flowing', label: 'In operation' },
  { value: 'building', label: 'Being built' }, { value: 'planned', label: 'Planned' }, { value: 'closed', label: 'Closed' },
] as const
const VIEWS = [{ value: 'list', label: 'Pipelines' }, { value: 'events', label: 'Events' }] as const

const number = (n: number) => n.toLocaleString('en-US')

/** The search box types at full speed; the address follows once typing pauses. */
function useQueryText(fromAddress: string, write: (q: string) => void) {
  const [q, setQ] = useState(fromAddress)
  const inAddress = useRef(fromAddress)

  // Back, forward or a link changed the address.
  useEffect(() => {
    if (fromAddress !== inAddress.current) {
      inAddress.current = fromAddress
      setQ(fromAddress)
    }
  }, [fromAddress])

  useEffect(() => {
    if (q === inAddress.current) return
    const t = setTimeout(() => {
      inAddress.current = q
      write(q)
    }, 300)
    return () => clearTimeout(t)
  }, [q, write])

  return [q, setQ] as const
}

function PipelinesPage() {
  const search = Route.useSearch()
  const navigate = Route.useNavigate()
  const { data, isLoading, refetch, isFetching } = usePipelines(false, true)
  const pipelines = data?.pipelines ?? NONE

  // Opening a pipeline adds a step to the history, so Back closes it. Filters do not.
  const set = useCallback(
    (change: Partial<PipelineSearch>, replace = true) =>
      void navigate({ search: (s) => ({ ...s, ...change }), replace }),
    [navigate],
  )
  const [q, setQ] = useQueryText(search.q ?? '', useCallback((v) => set({ q: v || undefined }), [set]))
  const query = useDeferredValue(q)

  const selected = useMemo(() => findPipeline(pipelines, search.id), [pipelines, search.id])
  const selectedId = selected?.id ?? null
  const close = useCallback(() => set({ id: undefined }), [set])
  const toggle = useCallback(
    (id: string) => (id === selectedId ? close() : set({ id }, false)),
    [selectedId, close, set],
  )
  // Rows and lines get one handler for life: a new one per selection would redraw every row.
  const toggleRef = useRef(toggle)
  useEffect(() => { toggleRef.current = toggle }, [toggle])
  const onSelect = useCallback((id: string) => toggleRef.current(id), [])

  const open = search.id != null
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, close])

  const type: CommodityFilter = search.type ?? 'all'
  const status: StateFilter = search.status ?? 'all'
  const view = search.view ?? 'list'
  const filtered = useMemo(() => filterPipelines(pipelines, { q: query, type, status }), [pipelines, query, type, status])

  const { mapped, stages } = useMemo(() => ({
    mapped: pipelines.filter((p) => p.geometry === 'route').length, stages: countStages(pipelines),
  }), [pipelines])
  const onMap = useMemo(() => filtered.filter((p) => p.geometry !== 'none').length, [filtered])
  const failed = !data && !isLoading

  return (
    <div className="flex h-full flex-col overflow-hidden">
      <div className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2 border-b border-border/60 bg-background/80 px-4 py-2">
        {data && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <span><span className="font-semibold text-foreground">{number(pipelines.length)}</span> pipelines</span>
            <span title="Pipelines whose real route is on the map. The others are drawn faint: from a few points, or straight between their two ends.">
              <span className="font-semibold text-foreground">{number(mapped)}</span> with their real route
            </span>
            <span>{number(stages.building)} being built, {number(stages.planned)} planned</span>
            <span className="font-medium text-red-400">{data.total_offline} offline</span>
            <span className="font-medium text-orange-400">{data.total_reduced} reduced</span>
          </div>
        )}
        <input
          type="search"
          aria-label="Search pipelines"
          className="h-7 w-56 rounded border border-border bg-muted/40 px-2.5 text-xs placeholder:text-muted-foreground focus:border-primary/60 focus:outline-none"
          placeholder="Name, operator or country"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
        <Toggle label="Commodity" options={COMMODITIES} value={type} onChange={(v) => set({ type: v === 'all' ? undefined : v })} />
        <Toggle label="Status" options={STATES} value={status} onChange={(v) => set({ status: v === 'all' ? undefined : v })} />
        {data && (
          <span className="ml-auto text-xs text-muted-foreground">
            {number(filtered.length)} shown / {number(onMap)} on map
          </span>
        )}
      </div>

      <p className="shrink-0 border-b border-border/60 bg-muted/20 px-4 py-1.5 text-[11px] leading-snug text-muted-foreground">
        {pipelineStatusNote(data?.gem_releases ?? {})} Data: Global Energy Monitor and World Monitor (CC BY 4.0), RexTag, EIA, OpenStreetMap contributors.
      </p>
      {data && !data.routes_loaded && (
        <p role="status" className="shrink-0 border-b border-border/60 bg-orange-500/10 px-4 py-1.5 text-[11px] text-orange-300">
          Part of the data could not be loaded: some pipelines are missing or drawn as a straight line for now.
        </p>
      )}

      <div className="flex min-h-0 flex-1 flex-col overflow-hidden md:flex-row">
        <div className="relative h-2/5 min-w-0 shrink-0 md:h-auto md:flex-1 md:shrink">
          {isLoading && (
            <div className="absolute inset-0 z-[1000] flex items-center justify-center bg-background/50">
              <div className="flex items-center gap-2 text-xs text-muted-foreground">
                <span className="h-2 w-2 animate-pulse rounded-full bg-primary" />
                Loading pipeline network...
              </div>
            </div>
          )}
          <PipelineMap pipelines={pipelines} shown={filtered} selected={selected} onSelect={onSelect} />
        </div>

        <div className="flex min-h-0 flex-1 flex-col overflow-hidden border-t border-border/60 bg-background md:w-80 md:flex-none md:border-l md:border-t-0">
          {selected && <PipelineCard p={selected} onClose={close} />}
          {data && open && !selected && (
            <p className="shrink-0 border-b border-border/60 bg-muted/20 p-3 text-xs text-muted-foreground">
              The pipeline in this link is no longer in the list.
            </p>
          )}
          {data && (
            <div className="shrink-0 border-b border-border/60 px-3 py-1.5">
              <Toggle label="Panel" options={VIEWS} value={view} onChange={(v) => set({ view: v === 'events' ? v : undefined })} />
            </div>
          )}
          <div className="min-h-0 flex-1 overflow-y-auto">
            {isLoading && <SkeletonListRows rows={9} />}
            {failed && (
              <div role="alert" className="px-6 py-12 text-center text-xs text-muted-foreground">
                <p className="mb-3">The pipelines could not be loaded.</p>
                <button
                  onClick={() => void refetch()}
                  disabled={isFetching}
                  className="rounded border border-border px-3 py-1.5 text-foreground hover:bg-muted/40 disabled:opacity-50"
                >
                  {isFetching ? 'Trying...' : 'Try again'}
                </button>
              </div>
            )}
            {data && view === 'list' && <PipelineList pipelines={filtered} selectedId={selectedId} onSelect={onSelect} />}
            {data && view === 'events' && (
              <EventTimeline pipelines={filtered} lost={data.lost_capacity} selectedId={selectedId} onSelect={onSelect} />
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
