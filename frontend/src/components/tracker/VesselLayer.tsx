import { useEffect, useRef } from 'react'
import { useMap } from 'react-leaflet'
import L from 'leaflet'
import 'leaflet.markercluster'
import type { MapVessel } from '@/lib/api'
import { positionNow } from '@/lib/deadReckoning'
import { parseUtc } from '@/lib/time'
import { hoverHtml, isStopped, markerLook, type MarkerLook } from '@/lib/vesselLook'

const DR_HZ = 2 // dead-reckoning update rate (times per second)

/**
 * Top-down vessel silhouette SVG: pointed bow at top (12 o'clock), wider amidships,
 * flat stern. CSS transform rotates it to heading/cog. Width=10, Height=16.
 */
function shipSvg(color: string, anchored: boolean): string {
  if (anchored) {
    // Stationary: filled square-ish diamond, no direction indicator
    return `<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10">
      <rect x="1" y="1" width="8" height="8" rx="1.5" fill="${color}" stroke="rgba(0,0,0,0.5)" stroke-width="1"/>
    </svg>`
  }
  // Underway: elongated hull with pointed bow at top
  return `<svg xmlns="http://www.w3.org/2000/svg" width="10" height="16" viewBox="0 0 10 16">
    <path d="M5,0 L9.5,5 L8.5,16 L1.5,16 L0.5,5 Z"
      fill="${color}" stroke="rgba(0,0,0,0.55)" stroke-width="0.8" stroke-linejoin="round"/>
    <line x1="5" y1="1" x2="5" y2="14" stroke="rgba(0,0,0,0.25)" stroke-width="0.6"/>
  </svg>`
}

function makeMarker(v: MapVessel, look: MarkerLook, headingArrows: boolean): L.Marker | L.CircleMarker {
  const { shape, color, course } = look
  if (shape === 'silent') {
    // Grey dimmed circle: last known position, no heading
    return L.circleMarker([v.lat, v.lon], {
      radius: 3,
      color: '#6b7280',
      weight: 1,
      fillColor: color,
      fillOpacity: 0.4,
    })
  }
  const stopped = shape === 'stopped'
  if (headingArrows) {
    return L.marker([v.lat, v.lon], {
      icon: L.divIcon({
        className: '',
        html: `<div style="transform:rotate(${course}deg);line-height:0">${shipSvg(color, stopped)}</div>`,
        iconSize: stopped ? [10, 10] : [10, 16],
        iconAnchor: stopped ? [5, 5] : [5, 8],
      }),
    })
  }
  return L.circleMarker([v.lat, v.lon], {
    radius: stopped ? 3 : 4,
    color,
    weight: stopped ? 2 : 1,
    fillColor: color,
    fillOpacity: stopped ? 0.5 : 0.85,
  })
}

type Drawn = { marker: L.Marker | L.CircleMarker; key: string }

/**
 * Renders vessels imperatively. The layer group is kept alive across 60s data polls: a marker
 * is moved in place, and replaced only when its look changes (the ship turned, stopped, went
 * silent or was heard again). The group is rebuilt only when the clustering or heading-arrows
 * toggle changes.
 */
export function VesselLayer({
  vessels,
  clustering,
  headingArrows,
  onSelect,
}: {
  vessels: MapVessel[]
  clustering: boolean
  headingArrows: boolean
  onSelect: (mmsi: number) => void
}) {
  const map = useMap()
  const groupRef = useRef<L.MarkerClusterGroup | L.LayerGroup | null>(null)
  const drawnRef = useRef<Map<number, Drawn>>(new Map())
  // Keep onSelect in a ref so data-diff effect can use latest version without re-running
  const onSelectRef = useRef(onSelect)
  useEffect(() => {
    onSelectRef.current = onSelect
  }, [onSelect])

  // Rebuild the group when clustering or headingArrows toggle changes
  useEffect(() => {
    const drawn = drawnRef.current
    drawn.clear()

    const group = clustering
      ? L.markerClusterGroup({ chunkedLoading: true, maxClusterRadius: 50 })
      : L.layerGroup()

    groupRef.current = group
    map.addLayer(group)

    return () => {
      map.removeLayer(group)
      groupRef.current = null
    }
  }, [map, clustering, headingArrows]) // headingArrows here so icons rebuild on toggle

  // Latest data by MMSI, read by the hover labels and the dead-reckoning loop
  const byMmsiRef = useRef<Map<number, MapVessel>>(new Map())
  // Parsed updated_ts as ms, so the loop does not parse a date per ship per tick
  const updatedMsRef = useRef<Map<number, number>>(new Map())

  useEffect(() => {
    const group = groupRef.current
    if (!group) return
    const drawn = drawnRef.current

    const byMmsi = new Map(vessels.map((v) => [v.mmsi, v]))
    byMmsiRef.current = byMmsi
    updatedMsRef.current = new Map(
      vessels.map((v) => [v.mmsi, parseUtc(v.updated_ts)?.getTime() ?? Date.now()]),
    )

    for (const [mmsi, { marker }] of drawn) {
      if (!byMmsi.has(mmsi)) {
        group.removeLayer(marker)
        drawn.delete(mmsi)
      }
    }

    const now = Date.now()
    for (const v of vessels) {
      const look = markerLook(v)
      const existing = drawn.get(v.mmsi)
      const at = positionNow(v, updatedMsRef.current.get(v.mmsi) ?? now, now)
      if (existing?.key === look.key) {
        existing.marker.setLatLng(at)
        continue
      }
      if (existing) group.removeLayer(existing.marker)
      const marker = makeMarker(v, look, headingArrows)
      marker.setLatLng(at)
      const { mmsi } = v
      marker.on('click', () => onSelectRef.current(mmsi))
      marker.bindTooltip(
        () => {
          const latest = byMmsiRef.current.get(mmsi)
          return latest ? hoverHtml(latest) : ''
        },
        { direction: 'top', offset: [0, -8], className: 'ship-label' },
      )
      group.addLayer(marker)
      drawn.set(mmsi, { marker, key: look.key })
    }
  }, [vessels, headingArrows, clustering])

  // Dead-reckoning animation: nudge markers at ~2 Hz between polls
  useEffect(() => {
    const timer = setInterval(() => {
      if (document.hidden) return
      const now = Date.now()
      for (const [mmsi, { marker }] of drawnRef.current) {
        const v = byMmsiRef.current.get(mmsi)
        if (v && !v.stale && !isStopped(v)) marker.setLatLng(positionNow(v, updatedMsRef.current.get(v.mmsi) ?? now, now))
      }
    }, 1000 / DR_HZ)
    return () => clearInterval(timer)
  }, []) // runs once per mount; reads latest data via refs

  return null
}
