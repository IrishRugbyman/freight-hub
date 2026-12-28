import { useEffect, useRef } from 'react'
import { useMap } from 'react-leaflet'
import L from 'leaflet'
import type { ReplayShip } from '@/lib/api'
import { positionAt } from '@/lib/replay'
import { colorFor } from '@/lib/segments'
import { escapeHtml } from '@/lib/vesselLook'

/** Draws every ship where it was at one frame of the replay. Canvas dots, moved in place. */
export function ReplayLayer({ ships, frame }: { ships: ReplayShip[]; frame: number }) {
  const map = useMap()
  const dotsRef = useRef<{ ship: ReplayShip; dot: L.CircleMarker }[]>([])
  const groupRef = useRef<L.LayerGroup | null>(null)

  useEffect(() => {
    const group = L.layerGroup().addTo(map)
    groupRef.current = group
    dotsRef.current = ships.map((ship) => {
      const color = colorFor(ship.kind, ship.segment)
      const dot = L.circleMarker([0, 0], { radius: 3.5, color, weight: 1, fillColor: color, fillOpacity: 0.8 })
      dot.bindTooltip(escapeHtml(ship.name || `MMSI ${ship.mmsi}`), { direction: 'top', className: 'ship-label' })
      return { ship, dot }
    })
    return () => {
      map.removeLayer(group)
      groupRef.current = null
    }
  }, [map, ships])

  useEffect(() => {
    const group = groupRef.current
    if (!group) return
    for (const { ship, dot } of dotsRef.current) {
      const at = positionAt(ship, frame)
      if (!at) {
        if (group.hasLayer(dot)) group.removeLayer(dot)
        continue
      }
      dot.setLatLng(at)
      if (!group.hasLayer(dot)) group.addLayer(dot)
    }
  }, [ships, frame, map])

  return null
}
