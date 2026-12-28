/**
 * deck.gl WebGL overlay for the vessel tracker.
 * Replaces the canvas marker layer with GPU-rendered ScatterplotLayer + optional HeatmapLayer.
 * This file is lazy-loaded (React.lazy) to keep deck.gl out of the initial bundle.
 */
import { useEffect, useRef } from 'react'
import { useMap } from 'react-leaflet'
import { LeafletLayer } from 'deck.gl-leaflet'
import { ScatterplotLayer, PathLayer } from '@deck.gl/layers'
import { HeatmapLayer } from '@deck.gl/aggregation-layers'
import L from 'leaflet'
import type { MapVessel, TrackPoint } from '@/lib/api'
import { colorFor, hexToRgb } from '@/lib/segments'
import { hoverHtml, isStopped, markerLook } from '@/lib/vesselLook'

export function DeckGLLayer({
  vessels,
  showHeatmap,
  onSelect,
  trailVessel,
  trailPoints,
}: {
  vessels: MapVessel[]
  showHeatmap: boolean
  onSelect: (mmsi: number) => void
  trailVessel?: MapVessel | null
  trailPoints?: TrackPoint[]
}) {
  const map = useMap()
  const layerRef = useRef<LeafletLayer | null>(null)

  // Build deck.gl layers from current props
  function buildLayers() {
    const layers = []

    if (showHeatmap) {
      layers.push(
        new HeatmapLayer({
          id: 'heatmap',
          data: vessels,
          getPosition: (d: MapVessel) => [d.lon, d.lat],
          getWeight: 1,
          radiusPixels: 40,
          intensity: 1,
          threshold: 0.05,
        })
      )
    }

    layers.push(
      new ScatterplotLayer({
        id: 'vessels',
        data: vessels,
        getPosition: (d: MapVessel) => [d.lon, d.lat],
        getFillColor: (d: MapVessel) => [...hexToRgb(markerLook(d).color), d.stale ? 100 : 255],
        getRadius: (d: MapVessel) => (d.stale || isStopped(d) ? 3 : 4),
        radiusUnits: 'pixels',
        pickable: true,
      })
    )

    if (trailVessel && trailPoints && trailPoints.length > 1) {
      const color = hexToRgb(colorFor(trailVessel.kind, trailVessel.segment))
      layers.push(
        new PathLayer({
          id: 'trail',
          data: [{ path: trailPoints.map((p) => [p.lon, p.lat]) }],
          getPath: (d) => d.path,
          getColor: [...color, 180] as [number, number, number, number],
          getWidth: 2,
          widthUnits: 'pixels',
        })
      )
    }

    return layers
  }

  // Create the LeafletLayer on mount
  useEffect(() => {
    const deckLayer = new LeafletLayer({ layers: buildLayers() })
    layerRef.current = deckLayer
    map.addLayer(deckLayer)
    return () => {
      map.removeLayer(deckLayer)
      layerRef.current = null
    }
  }, [map]) // eslint-disable-line react-hooks/exhaustive-deps

  // The deck.gl canvas gets no mouse events under Leaflet, so its own onClick never fires:
  // listen on the map and ask deck.gl what is under the pointer.
  const onSelectRef = useRef(onSelect)
  useEffect(() => {
    onSelectRef.current = onSelect
  }, [onSelect])
  useEffect(() => {
    const label = L.tooltip({ direction: 'top', offset: [0, -8], className: 'ship-label' })
    let pending = 0
    const shipAt = (p: L.Point): MapVessel | null => {
      const hit = layerRef.current?.pickObject({ x: p.x, y: p.y, radius: 5, layerIds: ['vessels'] })
      return (hit?.object as MapVessel | undefined) ?? null
    }
    const click = (e: L.LeafletMouseEvent) => {
      const ship = shipAt(e.containerPoint)
      if (ship) onSelectRef.current(ship.mmsi)
    }
    const move = (e: L.LeafletMouseEvent) => {
      cancelAnimationFrame(pending)
      pending = requestAnimationFrame(() => {
        const ship = shipAt(e.containerPoint)
        map.getContainer().style.cursor = ship ? 'pointer' : ''
        if (ship) label.setLatLng([ship.lat, ship.lon]).setContent(hoverHtml(ship)).addTo(map)
        else label.remove()
      })
    }
    map.on('click', click)
    map.on('mousemove', move)
    return () => {
      cancelAnimationFrame(pending)
      map.off('click', click)
      map.off('mousemove', move)
      map.getContainer().style.cursor = ''
      label.remove()
    }
  }, [map])

  // Update layers on every prop change without rebuilding the deck.gl instance
  useEffect(() => {
    layerRef.current?.setProps({ layers: buildLayers() })
  })

  return null
}
