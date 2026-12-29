import { useEffect, useRef } from 'react'
import { useMap } from 'react-leaflet'
import L from 'leaflet'
import { usePipelines, type PipelineSegment } from '@/lib/api'
import {
  capacityLabel, countryName, eventPeriod, findPipeline, hasOpenEvent, lengthLabel, pipelineLatLngs,
} from '@/lib/pipelines'
import { pipelineStatusLabel } from '@/lib/pipelineStatus'
import { escapeHtml } from '@/lib/vesselLook'

const STATE_COLOR: Record<string, string> = {
  offline: '#ef4444',
  reduced: '#f97316',
  flowing: '#6b7280',
  unknown: '#9ca3af',
}

const STATE_WEIGHT: Record<string, number> = {
  offline: 3,
  reduced: 2,
  flowing: 1,
  unknown: 1,
}

function popupHtml(p: PipelineSegment): string {
  const facts = [capacityLabel(p) || 'capacity unknown', lengthLabel(p)].filter(Boolean).join(' &middot; ')
  const status = escapeHtml(pipelineStatusLabel(p.physical_state, p.data_source, hasOpenEvent(p)))
  const color = p.physical_state === 'offline' || p.physical_state === 'reduced' ? STATE_COLOR[p.physical_state] : ''
  const stateLabel = color ? `<span style="color:${color};font-weight:600">${status}</span>` : status

  let html = `<div style="min-width:220px;max-width:300px;font-size:12px;line-height:1.5">
    <div style="font-weight:700;margin-bottom:4px">${escapeHtml(p.name)}</div>`

  if (p.owner) {
    html += `<div style="color:#9ca3af;margin-bottom:2px">${escapeHtml(p.owner)}</div>`
  }

  html += `<div style="margin-bottom:2px">${escapeHtml(countryName(p.from_country))} → ${escapeHtml(countryName(p.to_country))} &middot; ${escapeHtml(p.commodity)}</div>
    <div style="margin-bottom:2px">${facts}</div>`

  if (p.states_served) {
    html += `<div style="margin-bottom:2px;color:#d1d5db">States: ${escapeHtml(p.states_served)}</div>`
  }

  html += `<div style="margin-bottom:6px">Status: ${stateLabel}</div>`

  const event = p.events.find((e) => !e.end)
  if (event?.description) {
    html += `<div style="border-top:1px solid #555;padding-top:6px;color:#ccc">${escapeHtml(event.description)} (${escapeHtml(eventPeriod(event))})</div>`
  }

  html += `<a href="/pipelines?id=${encodeURIComponent(p.id)}">All details</a></div>`
  return html
}

function makeLine(p: PipelineSegment, highlight = false): L.Polyline | null {
  const latlngs = pipelineLatLngs(p)
  if (latlngs.length === 0) return null

  const color = STATE_COLOR[p.physical_state] ?? '#9ca3af'
  // L.polyline accepts LatLngExpression[][] for multi-segment rendering
  const line = L.polyline(latlngs, {
    color,
    weight: highlight ? 5 : (STATE_WEIGHT[p.physical_state] ?? 1),
    opacity: highlight ? 1 : 0.85,
    dashArray: p.physical_state === 'offline' && !highlight ? '6 4' : undefined,
  })
  line.bindPopup(popupHtml(p), { maxWidth: 300 })
  return line
}

/** Renders pipeline lines on the Leaflet map. Controlled by the pipelines layer toggle. */
export function PipelineLayer({ visible, highlightId }: { visible: boolean; highlightId?: string | null }) {
  const map = useMap()
  const { data } = usePipelines(false, visible)
  const linesRef = useRef<L.Polyline[]>([])
  const haloRef = useRef<L.Polyline | null>(null)

  useEffect(() => {
    linesRef.current.forEach((l) => map.removeLayer(l))
    linesRef.current = []
    if (haloRef.current) { map.removeLayer(haloRef.current); haloRef.current = null }

    if (!visible || !data) return

    const hp = findPipeline(data.pipelines, highlightId ?? undefined)

    // Draw all non-highlighted pipelines first (skip records with no position)
    for (const p of data.pipelines) {
      if (p === hp) continue
      const line = makeLine(p)
      if (!line) continue
      line.addTo(map)
      linesRef.current.push(line)
    }

    // Draw highlighted pipeline last (on top) with halo + fitBounds on full route
    if (hp) {
      const latlngs = pipelineLatLngs(hp)
      if (latlngs.length > 0) {
        const allPts = latlngs.flat()
        const bounds = L.latLngBounds(allPts)

        const halo = L.polyline(latlngs, {
          color: '#ffffff', weight: 10, opacity: 0.2, interactive: false,
        })
        halo.addTo(map)
        haloRef.current = halo

        const line = makeLine(hp, true)!
        line.addTo(map)
        linesRef.current.push(line)

        map.fitBounds(bounds, { padding: [80, 80], maxZoom: 6, animate: true })
        setTimeout(() => line.openPopup(bounds.getCenter()), 600)
      }
    }

    return () => {
      linesRef.current.forEach((l) => map.removeLayer(l))
      linesRef.current = []
      if (haloRef.current) { map.removeLayer(haloRef.current); haloRef.current = null }
    }
  }, [map, visible, data, highlightId])

  return null
}
