import { useState, useEffect, useMemo, useCallback, useRef } from 'react'
import { createFileRoute, useNavigate } from '@tanstack/react-router'
import { ChevronDown, ChevronUp, History, Loader2, X } from 'lucide-react'
import { isDesktopViewport } from '@/lib/viewport'
import { shipBounds } from '@/lib/bounds'
import { trackerCountLabel } from '@/lib/counts'
import {
  useChokepoints, useMapVessels, useMeta, useReplay, useVessel, useVesselStream, useVesselTrack, type Vessel,
} from '@/lib/api'
import { Panel } from '@/components/ui/panel'
import { ControlsPanel } from '@/components/tracker/ControlsPanel'
import { CountsPanel } from '@/components/tracker/CountsPanel'
import { RegionBar } from '@/components/tracker/RegionBar'
import { ReplayBar } from '@/components/tracker/ReplayBar'
import { VesselDetail } from '@/components/tracker/VesselDetail'
import { VesselMap, WORLD_VIEW, type FocusTarget } from '@/components/tracker/VesselMap'
import { DEFAULT_LAYERS, type Filters, type LayerState } from '@/components/tracker/types'
import { formatUtcTime } from '@/lib/time'
import {
  buildTrackerSearch, filtersFromSearch, hiddenFromSearch, parseTrackerSearch, type MapView,
} from '@/lib/trackerUrl'
import { classKey } from '@/lib/vesselLook'

export const Route = createFileRoute('/tracker')({
  validateSearch: parseTrackerSearch,
  component: TrackerPage,
})

const NO_SHIPS: never[] = []

function TrackerPage() {
  // The address is read once, on arrival, then kept in step with the page so it can be shared.
  const search = Route.useSearch()
  const [arrival] = useState(search)
  const hasPlace = arrival.lat != null && arrival.lon != null

  const [filters, setFilters] = useState<Filters>(() => filtersFromSearch(arrival))
  const [layers, setLayers] = useState<LayerState>({
    ...DEFAULT_LAYERS,
    pipelines: arrival.pipeline_id != null,
  })
  const [hidden, setHidden] = useState<Set<string>>(() => hiddenFromSearch(arrival))
  const [selectedMmsi, setSelectedMmsi] = useState<number | null>(arrival.mmsi ?? null)
  const [trailHours, setTrailHours] = useState<24 | 168>(24)
  const [focusTarget, setFocusTarget] = useState<FocusTarget | null>(null)
  const [initialView] = useState<MapView>(() =>
    hasPlace ? { lat: arrival.lat!, lon: arrival.lon!, z: arrival.z ?? 12 } : WORLD_VIEW,
  )
  const [view, setView] = useState<MapView | null>(hasPlace ? initialView : null)
  // Legend starts open on desktop only: on a phone it would sit on top of the map.
  const [legendOpen, setLegendOpen] = useState(isDesktopViewport)
  const [replayOpen, setReplayOpen] = useState(false)
  const [replayPlaying, setReplayPlaying] = useState(false)
  const [replayFrame, setReplayFrame] = useState(0)
  const pipelineId = arrival.pipeline_id ?? null

  const navigate = useNavigate()
  useEffect(() => {
    const next = buildTrackerSearch({ filters, hidden, mmsi: selectedMmsi, view, pipelineId })
    navigate({ to: '/tracker', search: next, replace: true, resetScroll: false })
  }, [navigate, filters, hidden, selectedMmsi, view, pipelineId])

  const query = useMemo(() => ({ ...filters, ocean: layers.oceanOnly || undefined }), [filters, layers.oceanOnly])
  const { data: loaded = NO_SHIPS, isLoading, isError, dataUpdatedAt, isPlaceholderData } = useMapVessels(query)
  useVesselStream(query, layers.deckgl)
  const { data: meta } = useMeta()
  const { data: regions = NO_SHIPS } = useChokepoints()
  const { data: selected, isError: selectedFailed } = useVessel(selectedMmsi)
  const { data: trailPoints } = useVesselTrack(selectedMmsi, trailHours)
  const replay = useReplay(filters, replayOpen)

  /** Everything the filters let through; the legend counts these. */
  const listed = useMemo(() => (layers.hideStale ? loaded.filter((v) => !v.stale) : loaded), [loaded, layers.hideStale])
  const vessels = useMemo(
    () => (hidden.size === 0 ? listed : listed.filter((v) => !hidden.has(classKey(v)))),
    [listed, hidden],
  )
  // The open ship is always drawn, even when the filters hide its kind (a link to a small ship).
  const drawn = useMemo(
    () => (selected && !vessels.some((v) => v.mmsi === selected.mmsi) ? [...vessels, selected] : vessels),
    [vessels, selected],
  )
  const reportingNow = useMemo(() => vessels.filter((v) => !v.stale).length, [vessels])

  const replayShips = useMemo(() => {
    const ships = replay.data?.ships ?? NO_SHIPS
    return hidden.size === 0 ? ships : ships.filter((s) => !hidden.has(classKey(s)))
  }, [replay.data, hidden])

  // A link that names a ship and no place: go to the ship once its position is known.
  const mustFind = useRef(arrival.mmsi != null && !hasPlace)
  useEffect(() => {
    if (!mustFind.current || !selected) return
    mustFind.current = false
    if (selected.mmsi === arrival.mmsi) setFocusTarget({ lat: selected.lat, lon: selected.lon })
  }, [selected, arrival.mmsi])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setSelectedMmsi(null)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  function handleSearchSelect(v: Vessel) {
    setReplayOpen(false)
    setSelectedMmsi(v.mmsi)
    setFocusTarget({ lat: v.lat, lon: v.lon })
  }

  function handleFilters(f: Filters) {
    setFilters(f)
    if (f.region === filters.region) return
    // Frame the ships there; with none loaded, the area we listen to.
    const bbox =
      shipBounds(vessels.filter((v) => v.region === f.region)) ?? regions.find((r) => r.region === f.region)?.bbox
    setFocusTarget(f.region && bbox ? { bbox } : 'world')
  }

  function openReplay() {
    setSelectedMmsi(null)
    setReplayFrame(0)
    setReplayPlaying(true)
    setReplayOpen(true)
  }

  const closeReplay = useCallback(() => {
    setReplayPlaying(false)
    setReplayOpen(false)
  }, [])

  return (
    <div className="relative h-full">
      <VesselMap
        vessels={drawn}
        layers={layers}
        onSelect={setSelectedMmsi}
        trailVessel={selected}
        trailPoints={trailPoints ?? []}
        focusTarget={focusTarget}
        initialView={initialView}
        onView={setView}
        replay={replayOpen ? { ships: replayShips, frame: replayFrame } : null}
        highlightPipelineId={pipelineId}
      />

      {/* between the two panels on a wide screen, on its own row below them on a narrow one */}
      <div className="absolute inset-x-3 top-14 z-[999] lg:left-64 lg:right-52 lg:top-3">
        <RegionBar
          vessels={vessels}
          onGo={(bbox) => setFocusTarget(bbox ? { bbox } : 'world')}
        />
      </div>

      {/* left: unified controls panel */}
      <div className="absolute left-3 top-3 z-[1000]">
        <ControlsPanel
          filters={filters}
          layers={layers}
          regions={meta?.regions ?? []}
          onFiltersChange={handleFilters}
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
                <CountsPanel vessels={listed} hidden={hidden} onHiddenChange={setHidden} />
              </div>
            )}
          </Panel>
        )}

        {selectedMmsi != null && (
          <div className="pointer-events-auto flex min-h-0 w-full justify-end max-md:fixed max-md:inset-x-3 max-md:bottom-28 max-md:top-auto max-md:max-h-[50svh] max-md:w-auto">
            <Panel className="flex min-h-0 w-full flex-col overflow-hidden md:w-64">
              {selected ? (
                <VesselDetail
                  vessel={selected}
                  trailHours={trailHours}
                  onTrailHoursChange={setTrailHours}
                  onClose={() => setSelectedMmsi(null)}
                />
              ) : (
                <div className="flex items-start gap-2 px-3 py-2 text-xs text-muted-foreground">
                  <span className="flex-1 py-1">
                    {selected === null
                      ? `Ship ${selectedMmsi} has not been heard in the last ${meta?.feed?.visible_hours ?? 24} h`
                      : selectedFailed
                        ? 'Ship details unavailable, retrying'
                        : 'Loading...'}
                  </span>
                  <button onClick={() => setSelectedMmsi(null)} aria-label="Close" className="p-1.5 hover:text-foreground">
                    <X size={14} />
                  </button>
                </div>
              )}
            </Panel>
          </div>
        )}
      </div>

      {/* status strip - centered bottom so it doesn't overlap left panel or zoom control */}
      <div
        className={`absolute bottom-11 left-1/2 z-[1000] w-max -translate-x-1/2 lg:bottom-6 ${
          replayOpen ? 'max-w-[calc(100vw-1.5rem)] max-md:bottom-28' : 'max-w-[calc(100vw-7rem)]'
        } ${selectedMmsi != null ? 'max-md:hidden' : ''}`}
      >
        {replayOpen ? (
          <div className="w-[calc(100vw-1.5rem)] md:w-[36rem]">
            <ReplayBar
              frames={replay.data?.frames ?? NO_SHIPS}
              frame={replayFrame}
              playing={replayPlaying}
              loading={replay.isLoading}
              failed={replay.isError}
              onFrame={setReplayFrame}
              onPlaying={setReplayPlaying}
              onClose={closeReplay}
            />
          </div>
        ) : (
        <Panel className="flex items-center gap-3 px-3 py-1.5 text-xs text-muted-foreground">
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
            <>
              <span className="md:hidden">
                {vessels.length.toLocaleString('en-US')} ships in the last {meta?.feed?.visible_hours ?? 24} h
              </span>
              <span className="max-md:hidden">
                {trackerCountLabel({
                  shown: vessels.length,
                  reportingNow: reportingNow,
                  oceanOnly: layers.oceanOnly,
                  hideStale: layers.hideStale,
                  staleHours: meta?.feed?.stale_hours,
                  visibleHours: meta?.feed?.visible_hours,
                })}{' '}
                · updated {dataUpdatedAt ? formatUtcTime(dataUpdatedAt) : '?'}
              </span>
            </>
          )}
          <button
            type="button"
            onClick={openReplay}
            className="flex shrink-0 items-center gap-1 rounded px-1.5 py-1 font-medium text-primary hover:bg-muted"
          >
            <History size={12} /> Replay 24 h
          </button>
        </Panel>
        )}
      </div>
    </div>
  )
}
