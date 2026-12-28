// Framing a group of ships on the map (pure, unit-tested).

export type Bbox = [[number, number], [number, number]]

/** Share of ships that may be left out at each edge, so one straggler does not set the zoom. */
const TRIM = 0.05
/** Smallest half-height and half-width in degrees, so a single ship is not a zero-size box. */
const PAD = 0.05

/** Box holding most of these positions, as ((south, west), (north, east)). Null when empty. */
export function shipBounds(points: { lat: number; lon: number }[]): Bbox | null {
  if (points.length === 0) return null
  const span = (values: number[]): [number, number] => {
    const s = [...values].sort((a, b) => a - b)
    const cut = Math.floor(s.length * TRIM)
    return [s[cut] - PAD, s[s.length - 1 - cut] + PAD]
  }
  const [south, north] = span(points.map((p) => p.lat))
  const [west, east] = span(points.map((p) => p.lon))
  return [[south, west], [north, east]]
}
