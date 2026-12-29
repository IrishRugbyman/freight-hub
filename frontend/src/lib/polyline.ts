// Routes travel as Google encoded polylines with 3 decimals (about 110 m): a third of their JSON.
// The backend packs them in market-data's loaders/route_geometry.py.

const SCALE = 1000

/** The [lat, lon] points of one encoded line. */
export function decodeLine(text: string): [number, number][] {
  const points: [number, number][] = []
  const at = [0, 0]
  let axis = 0
  let value = 0
  let shift = 0
  for (let i = 0; i < text.length; i++) {
    const b = text.charCodeAt(i) - 63
    value |= (b & 0x1f) << shift
    if (b & 0x20) {
      shift += 5
      continue
    }
    at[axis] += value & 1 ? ~(value >> 1) : value >> 1
    if (axis === 1) points.push([at[0] / SCALE, at[1] / SCALE])
    axis = 1 - axis
    value = shift = 0
  }
  return points
}
