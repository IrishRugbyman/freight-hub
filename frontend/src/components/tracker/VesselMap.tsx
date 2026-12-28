import { useEffect, useRef, Suspense, lazy } from 'react'
import { MapContainer, ZoomControl, useMap } from 'react-leaflet'
import type { Bbox } from '@/lib/bounds'
import type { MapVessel, ReplayShip, TrackPoint } from '@/lib/api'
import type { MapView } from '@/lib/trackerUrl'
import type { LayerState } from './types'
import { VectorBasemap } from './VectorBasemap'
import { VesselLayer } from './VesselLayer'
import { ChokepointLayer } from './ChokepointLayer'
import { TrailLayer } from './TrailLayer'
import { SelectedRing } from './SelectedRing'
import { ReplayLayer } from './ReplayLayer'
import { EventPinsLayer } from './EventPinsLayer'
import { PipelineLayer } from './PipelineLayer'
import { RiskLayer } from './RiskLayer'
import { useHighRiskPositions } from '@/lib/api'
import { colorFor } from '@/lib/segments'
import { isDesktopViewport } from '@/lib/viewport'
import { AIS_MAP_CREDIT } from '@/lib/aisSource'

const DeckGLLayer = lazy(() =>
  import('./DeckGLLayer').then((m) => ({ default: m.DeckGLLayer }))
)

export type FocusTarget = { lat: number; lon: number } | { bbox: Bbox } | 'world'

const SHIP_ZOOM = 12

export const WORLD_VIEW: MapView = { lat: 20, lon: 40, z: 3 }

function MapFocuser({ target }: { target: FocusTarget | null }) {
  const map = useMap()
  useEffect(() => {
    if (!target) return
    if (target === 'world') map.setView([WORLD_VIEW.lat, WORLD_VIEW.lon], WORLD_VIEW.z)
    else if ('bbox' in target) map.fitBounds(target.bbox)
    else {
      // On a phone the ship panel covers the lower half: put the ship above it.
      const dy = isDesktopViewport() ? 0 : map.getSize().y * 0.25
      const at = map.project([target.lat, target.lon], SHIP_ZOOM).add([0, dy])
      map.setView(map.unproject(at, SHIP_ZOOM), SHIP_ZOOM, { animate: true })
    }
  }, [map, target])
  return null
}

/** Reports where the map is after each move, for the page's address. */
function ViewReporter({ onView }: { onView: (v: MapView) => void }) {
  const map = useMap()
  const cb = useRef(onView)
  useEffect(() => {
    cb.current = onView
  }, [onView])
  useEffect(() => {
    const report = () => {
      const c = map.getCenter().wrap()
      cb.current({ lat: c.lat, lon: c.lng, z: map.getZoom() })
    }
    map.on('moveend', report)
    return () => {
      map.off('moveend', report)
    }
  }, [map])
  return null
}

/** Credits the ship data in the map's own attribution line, beside the basemap's. */
function ShipCredit() {
  const map = useMap()
  useEffect(() => {
    map.attributionControl.addAttribution(AIS_MAP_CREDIT)
    return () => {
      map.attributionControl?.removeAttribution(AIS_MAP_CREDIT)
    }
  }, [map])
  return null
}

/** The Leaflet map + its active layers. Zoom control moved to bottom-right. */
export function VesselMap({
  vessels,
  layers,
  onSelect,
  trailVessel,
  trailPoints,
  focusTarget,
  initialView,
  onView,
  replay,
  highlightPipelineId,
}: {
  vessels: MapVessel[]
  layers: LayerState
  onSelect: (mmsi: number) => void
  trailVessel?: MapVessel | null
  trailPoints?: TrackPoint[]
  focusTarget: FocusTarget | null
  initialView: MapView
  onView: (v: MapView) => void
  /** Set while the replay is open: replaces the live ships. */
  replay: { ships: ReplayShip[]; frame: number } | null
  highlightPipelineId?: string | null
}) {
  const { data: riskData } = useHighRiskPositions(60, layers.riskOverlay)
  const riskPositions = layers.riskOverlay ? (riskData?.rows ?? []) : []

  return (
    <MapContainer
      center={[initialView.lat, initialView.lon]}
      zoom={initialView.z}
      minZoom={2}
      // leaflet.markercluster reads map.getMaxZoom(); the vector basemap is not a TileLayer
      // and so supplies none, which made toggling clustering throw "Map has no maxZoom".
      maxZoom={18}
      worldCopyJump
      className="h-full w-full"
      preferCanvas
      zoomControl={false}
    >
      <VectorBasemap />
      <ShipCredit />
      <ZoomControl position="bottomright" />
      <ViewReporter onView={onView} />
      {replay ? (
        <ReplayLayer ships={replay.ships} frame={replay.frame} />
      ) : layers.deckgl ? (
        <Suspense fallback={null}>
          <DeckGLLayer
            vessels={vessels}
            showHeatmap={layers.heatmap}
            onSelect={onSelect}
            trailVessel={trailVessel}
            trailPoints={trailPoints ?? []}
          />
        </Suspense>
      ) : (
        <>
          <VesselLayer
            vessels={vessels}
            clustering={layers.clustering}
            headingArrows={layers.headingArrows}
            onSelect={onSelect}
          />
          {trailVessel && trailPoints && trailPoints.length > 0 && (
            <TrailLayer
              mmsi={trailVessel.mmsi}
              points={trailPoints}
              color={colorFor(trailVessel.kind, trailVessel.segment)}
              tipLat={trailVessel.lat}
              tipLon={trailVessel.lon}
            />
          )}
        </>
      )}
      {trailVessel && !replay && <SelectedRing ship={trailVessel} moving={!layers.deckgl} />}
      {layers.chokepoints && <ChokepointLayer />}
      <EventPinsLayer visible={layers.eventPins} />
      <PipelineLayer visible={layers.pipelines} highlightId={highlightPipelineId} />
      {!replay && layers.riskOverlay && riskPositions.length > 0 && (
        <RiskLayer
          positions={riskPositions}
          onSelect={(pos) => onSelect(pos.mmsi)}
        />
      )}
      <MapFocuser target={focusTarget} />
    </MapContainer>
  )
}
