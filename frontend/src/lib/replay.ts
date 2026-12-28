// Reading the change-only paths of /api/replay (pure, unit-tested).
import type { ReplayShip } from '@/lib/api'

/** Position at a frame, or null when the ship was not being heard then. */
export function positionAt(ship: ReplayShip, frame: number): [number, number] | null {
  let lo = 0
  let hi = ship.f.length - 1
  let at = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (ship.f[mid] <= frame) {
      at = mid
      lo = mid + 1
    } else hi = mid - 1
  }
  if (at < 0) return null
  const lat = ship.lat[at]
  const lon = ship.lon[at]
  return lat == null || lon == null ? null : [lat, lon]
}
