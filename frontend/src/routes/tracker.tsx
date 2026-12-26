import { useState, useEffect, useRef, useMemo } from 'react'
import { createFileRoute } from '@tanstack/react-router'
import { ChevronDown, ChevronUp, Loader2 } from 'lucide-react'
import { isDesktopViewport } from '@/lib/viewport'
import { trackerCountLabel } from '@/lib/counts'
import { useMeta, useVessels, useVesselStream, useVesselTrack, type Vessel } from '@/lib/api'
import { Panel } from '@/components/ui/panel'
import { ControlsPanel } from '@/components/tracker/ControlsPanel'
import { CountsPanel } from '@/components/tracker/CountsPanel'
import { VesselDetail } from '@/components/tracker/VesselDetail'
import { VesselMap } from '@/components/tracker/VesselMap'
import { DEFAULT_LAYERS, type Filters, type LayerState } from '@/components/tracker/types'
import { formatUtcTime } from '@/lib/time'

export const Route = createFileRoute('/tracker')({
  validateSearch: (search: Record<string, unknown>) => ({
    mmsi: typeof search.mmsi === 'number' ? search.mmsi : undefined,
    lat: typeof search.lat === 'number' ? search.lat : undefined,
    lon: typeof search.lon === 'number' ? search.lon : undefined,
    pipeline_id: typeof search.pipeline_id === 'string' ? search.pipeline_id : undefined,
  }),
  component: TrackerPage,
})

function TrackerPage() {
  const [filters, setFilters] = useState<Filters>({})
  const [layers, setLayers] = useState<LayerState>(DEFAULT_LAYERS)
  const [selected, setSelected] = useState<Vessel | null>(null)
  const [trailHours, setTrailHours] = useState<24 | 168>(24)
  const [focusTarget, setFocusTarget] = useState<{ lat: number; lon: number } | null>(null)
  // Legend starts open on desktop only: on a phone it would sit on top of the map.
  const [legendOpen, setLegendOpen] = useState(isDesktopViewport)
  const [highlightPipelineId, setHighlightPipelineId] = useState<string | null>(null)

  const { data: rawVessels = [], isLoading, isError, dataUpdatedAt, isPlaceholderData } = useVessels(filters)
  const vessels = useMemo(() => {
    let vs = rawVessels
    if (layers.oceanOnly) vs = vs.filter((v) => v.segment !== 'Small')
    if (layers.hideStale) vs = vs.filter((v) => !v.stale)
    return vs
  }, [rawVessels, layers.oceanOnly, layers.hideStale])
  const reportingNow = useMemo(() => vessels.filter((v) => !v.stale).length, [vessels])
  useVesselStream(filters, layers.deckgl)
  const { data: meta } = useMeta()
  const { data: trailPoints } = useVesselTrack(selected?.mmsi ?? null, trailHours)

  // URL params passed from the events/fleet/pipelines pages
  const { mmsi: urlMmsi, lat: urlLat, lon: urlLon, pipeline_id: urlPipelineId } = Route.useSearch()
  const urlRef = useRef({ mmsi: urlMmsi, lat: urlLat, lon: urlLon, handled: false })

  // Zoom to event location immediately on mount; or activate pipeline highlight
  useEffect(() => {
    const { lat, lon } = urlRef.current
    if (lat != null && lon != null) setFocusTarget({ lat, lon })
    if (urlPipelineId) {
      setHighlightPipelineId(urlPipelineId)
      setLayers((l) => ({ ...l, pipelines: true }))
    }
  }, [])

  // Once vessels load, select the vessel by mmsi from URL
  useEffect(() => {
    const p = urlRef.current
    if (p.handled || p.mmsi == null || vessels.length === 0) return
    const v = vessels.find((v) => v.mmsi === p.mmsi)
    if (v) {
      setSelected(v)
      p.handled = true
    }
  }, [vessels])

  function handleSearchSelect(v: Vessel) {
    setSelected(v)
    setFocusTarget(v)
  }

  return (
    <div className="relative h-full">
      <VesselMap
        vessels={vessels}
        layers={layers}
        onSelect={(v) => { setSelected(v); setFocusTarget(null) }}
        trailVessel={selected}
        trailPoints={trailPoints ?? []}
        focusTarget={focusTarget}
        highlightPipelineId={highlightPipelineId}
      />

      {/* left: unified controls panel */}
      <div className="absolute left-3 top-3 z-[1000]">
        <ControlsPanel
          filters={filters}
          layers={layers}
          regions={meta?.regions ?? []}
          vessels={vessels}
          onFiltersChange={setFilters}
          onLayersChange={setLayers}
          onVesselSelect={handleSearchSelect}
        />
      </div>

      {/* right column: legend, then the selected vessel. One flex column so the two can never
          overlap and the detail panel scrolls inside whatever height is left. On a phone the
          detail becomes a bottom sheet instead. */}
      <div className="pointer-events-none absolute bottom-16 right-3 top-3 z-[1000] flex w-44 flex-col items-end gap-2 md:w-64">
        {layers.counts && (
          <Panel className="pointer-events-auto w-44 shrink-0">
            <button
              type="button"
              onClick={() => setLegendOpen((o) => !o)}
              aria-expanded={legendOpen}
              aria-controls="tracker-legend"
              className="flex w-full items-center justify-between px-3 py-2 text-[11px] font-semibold text-muted-foreground hover:text-foreground"
            >
              Legend
              {legendOpen ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
            </button>
            {legendOpen && (
              <div id="tracker-legend" className="border-t border-border">
                <CountsPanel vessels={vessels} />
              </div>
            )}
          </Panel>
        )}

        {selected && (
          <div className="pointer-events-auto flex min-h-0 w-full justify-end max-md:fixed max-md:inset-x-3 max-md:bottom-28 max-md:top-auto max-md:max-h-[50svh]">
            <Panel className="flex min-h-0 w-full flex-col overflow-hidden md:w-64">
              <VesselDetail
                vessel={selected}
                trailHours={trailHours}
                onTrailHoursChange={setTrailHours}
                onClose={() => setSelected(null)}
              />
            </Panel>
          </div>
        )}
      </div>

      {/* status strip - centered bottom so it doesn't overlap left panel or zoom control */}
      <div className="absolute bottom-11 left-1/2 z-[1000] w-max max-w-[calc(100vw-7rem)] lg:bottom-6 -translate-x-1/2">
        <Panel className="px-3 py-1.5 text-xs text-muted-foreground">
          {isLoading ? (
            <span className="flex items-center gap-1.5">
              <Loader2 size={12} className="animate-spin" /> Loading...
            </span>
          ) : isError && !isPlaceholderData ? (
            <span className="text-destructive">Feed unavailable, retrying</span>
          ) : isError && isPlaceholderData ? (
            <span className="text-yellow-500">Refreshing...</span>
          ) : vessels.length === 0 ? (
            <span>No vessels match</span>
          ) : (
            <span>
              {trackerCountLabel({
                shown: vessels.length,
                reportingNow: reportingNow,
                oceanOnly: layers.oceanOnly,
                hideStale: layers.hideStale,
                staleHours: meta?.feed?.stale_hours,
                visibleHours: meta?.feed?.visible_hours,
              })}{' '}
              · updated{' '}
              {dataUpdatedAt ? formatUtcTime(dataUpdatedAt) : '?'}
            </span>
          )}
        </Panel>
      </div>
    </div>
  )
}
