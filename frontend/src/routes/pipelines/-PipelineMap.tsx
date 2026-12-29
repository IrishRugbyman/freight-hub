import { useEffect, useRef, useState } from 'react'
import { MapContainer, ZoomControl, useMap } from 'react-leaflet'
import L from 'leaflet'
import { VectorBasemap } from '@/components/tracker/VectorBasemap'
import type { PipelineSegment } from '@/lib/api'
import { pipelineLatLngs } from '@/lib/pipelines'
import { pipelineStage } from '@/lib/pipelineStatus'
import { COMMODITY, PIPELINE_STATE } from '@/lib/status'

const ROUGH_OPACITY = 0.35
const CLOSED = '#94a3b8'
const DOTS = '1 5'

function lineStyle(p: PipelineSegment, selected: boolean): L.PolylineOptions {
  const stage = pipelineStage(p)
  const color =
    p.physical_state === 'offline' || p.physical_state === 'reduced'
      ? PIPELINE_STATE[p.physical_state].hex
      : stage === 'closed' ? CLOSED : COMMODITY[p.commodity === 'oil' ? 'oil' : 'gas'].hex
  if (selected) return { color, weight: 4, opacity: 1 }
  if (stage === 'disrupted') return { color, weight: 2, opacity: 0.95 }
  if (stage === 'closed') return { color, weight: 1, opacity: ROUGH_OPACITY }
  return { color, weight: 1.5, opacity: p.geometry === 'route' || p.geometry === 'site' ? 0.7 : ROUGH_OPACITY }
}

function dashes(p: PipelineSegment): string | undefined {
  if (p.physical_state === 'offline') return '7 5'
  const stage = pipelineStage(p)
  return stage === 'planned' || stage === 'building' ? DOTS : undefined
}

/**
 * One Leaflet line per pipeline, built once per dataset. A filter only adds and removes lines:
 * rebuilding them all (20,000 pieces) on each key typed took a third of a second. Lines that matter
 * are built last, so they end up on top.
 */
function PipelineLines({
  pipelines, shown, selected, onSelect,
}: {
  pipelines: PipelineSegment[]
  shown: PipelineSegment[]
  selected: PipelineSegment | null
  onSelect: (id: string) => void
}) {
  const map = useMap()
  const lines = useRef(new Map<string, L.Path>())
  const selectRef = useRef(onSelect)
  useEffect(() => { selectRef.current = onSelect }, [onSelect])

  useEffect(() => {
    const built = new Map<string, L.Path>()
    for (const p of [...pipelines].reverse()) {
      const latlngs = pipelineLatLngs(p)
      if (latlngs.length === 0) continue
      const line = p.site
        ? L.circleMarker(latlngs[0][0], { ...lineStyle(p, false), radius: 3 })
        : L.polyline(latlngs, { ...lineStyle(p, false), dashArray: dashes(p) })
      line.on('click', () => selectRef.current(p.id))
      built.set(p.id, line)
    }
    lines.current = built
    return () => built.forEach((l) => l.remove())
  }, [map, pipelines])

  // An open pipeline stays drawn when a filter hides it from the list: its card is still open.
  useEffect(() => {
    const visible = new Set(shown.map((p) => p.id))
    if (selected) visible.add(selected.id)
    lines.current.forEach((line, id) => {
      if (visible.has(id)) line.addTo(map)
      else line.remove()
    })
  }, [map, pipelines, shown, selected])

  useEffect(() => {
    const line = selected && lines.current.get(selected.id)
    if (!line) return
    line.setStyle(lineStyle(selected, true)).bringToFront()
    return () => { line.setStyle(lineStyle(selected, false)) }
  }, [pipelines, selected])

  return null
}

/** Frames a pipeline each time it is opened, also when it is closed and opened again. */
function ZoomToSelected({ selected }: { selected: PipelineSegment | null }) {
  const map = useMap()
  const id = selected?.id
  useEffect(() => {
    const points = selected ? pipelineLatLngs(selected).flat() : []
    if (points.length === 0) return
    const pad = Math.min(60, map.getSize().x / 8, map.getSize().y / 8)
    map.fitBounds(L.latLngBounds(points), { padding: [pad, pad], maxZoom: 7, animate: true })
  }, [map, id]) // eslint-disable-line react-hooks/exhaustive-deps

  return null
}

function LegendRow({ color, children, faint, line = 'solid' }: {
  color: string; children: string; faint?: boolean; line?: 'solid' | 'dashed' | 'dotted'
}) {
  return (
    <div className="flex items-center gap-1.5">
      <span
        className="w-5 border-t-2"
        style={{ borderColor: color, borderStyle: line, opacity: faint ? ROUGH_OPACITY : 1 }}
      />
      {children}
    </div>
  )
}

export function PipelineMap(props: {
  pipelines: PipelineSegment[]
  shown: PipelineSegment[]
  selected: PipelineSegment | null
  onSelect: (id: string) => void
}) {
  // The tolerance makes a 1.5 px line possible to hit with a finger.
  const [renderer] = useState(() => L.canvas({ tolerance: 6 }))
  return (
    <>
      <MapContainer
        center={[25, 20]}
        zoom={2}
        minZoom={2}
        worldCopyJump
        className="h-full w-full"
        renderer={renderer}
        zoomControl={false}
      >
        <VectorBasemap />
        <ZoomControl position="bottomright" />
        <PipelineLines {...props} />
        <ZoomToSelected selected={props.selected} />
      </MapContainer>
      {/* On a phone the map is small: the legend makes room for an open pipeline. */}
      <div className={`absolute bottom-8 left-3 z-[1000] space-y-1 rounded border border-border bg-background/90 p-2 text-[10px] text-muted-foreground backdrop-blur ${props.selected ? 'hidden md:block' : ''}`}>
        <LegendRow color={COMMODITY.oil.hex}>Oil</LegendRow>
        <LegendRow color={COMMODITY.gas.hex}>Gas</LegendRow>
        <LegendRow color={PIPELINE_STATE.reduced.hex}>Reduced</LegendRow>
        <LegendRow color={PIPELINE_STATE.offline.hex} line="dashed">Offline</LegendRow>
        <LegendRow color="currentColor" line="dotted">Planned, being built</LegendRow>
        <LegendRow color="currentColor" faint>Rough or closed</LegendRow>
      </div>
    </>
  )
}
