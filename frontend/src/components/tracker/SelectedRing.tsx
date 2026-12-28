import { useEffect, useRef } from 'react'
import { CircleMarker } from 'react-leaflet'
import type L from 'leaflet'
import type { MapVessel } from '@/lib/api'
import { positionNow } from '@/lib/deadReckoning'
import { parseUtc } from '@/lib/time'

/**
 * Rings the open ship, so it can be found among its neighbours. `moving` follows the
 * estimated position the ship's own marker is drawn at; WebGL mode draws the last fix.
 */
export function SelectedRing({ ship, moving }: { ship: MapVessel; moving: boolean }) {
  const ref = useRef<L.CircleMarker | null>(null)

  useEffect(() => {
    const fixMs = parseUtc(ship.updated_ts)?.getTime()
    const place = () => {
      const now = Date.now()
      ref.current?.setLatLng(moving ? positionNow(ship, fixMs ?? now, now) : [ship.lat, ship.lon])
    }
    place()
    if (!moving) return
    const timer = setInterval(place, 500)
    return () => clearInterval(timer)
  }, [ship, moving])

  return (
    <CircleMarker
      ref={ref}
      center={[ship.lat, ship.lon]}
      radius={15}
      interactive={false}
      pathOptions={RING}
    />
  )
}

const RING = { color: '#ffffff', weight: 1.5, opacity: 0.9, fillOpacity: 0.08 }
