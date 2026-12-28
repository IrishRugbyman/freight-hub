// The tracker's address: what a shared link carries (pure, unit-tested).
import type { VesselFilters } from '@/lib/api'

export interface TrackerSearch {
  mmsi?: number
  lat?: number
  lon?: number
  /** Map zoom. Links from other pages leave it out and get a close-up. */
  z?: number
  pipeline_id?: string
  kind?: string
  segment?: string
  region?: string
  flag?: string
  foc?: boolean
  shadow?: boolean
  /** Legend rows switched off, comma-separated `kind/segment`. */
  hide?: string
}

const num = (v: unknown, min: number, max: number) =>
  typeof v === 'number' && v >= min && v <= max ? v : undefined
const str = (v: unknown) => (typeof v === 'string' && v !== '' ? v : undefined)

/** Keeps only well-formed values: the address bar is user input. */
export function parseTrackerSearch(s: Record<string, unknown>): TrackerSearch {
  return {
    mmsi: num(s.mmsi, 1, 999_999_999),
    lat: num(s.lat, -90, 90),
    lon: num(s.lon, -360, 360),
    z: num(s.z, 2, 18),
    pipeline_id: str(s.pipeline_id),
    kind: str(s.kind),
    segment: str(s.segment),
    region: str(s.region),
    flag: str(s.flag),
    foc: s.foc === true || undefined,
    shadow: s.shadow === true || undefined,
    hide: str(s.hide),
  }
}

export interface MapView {
  lat: number
  lon: number
  z: number
}

export function buildTrackerSearch(p: {
  filters: VesselFilters
  hidden: ReadonlySet<string>
  mmsi: number | null
  view: MapView | null
  pipelineId: string | null
}): TrackerSearch {
  const { kind, segment, region, flag, foc, shadow } = p.filters
  return parseTrackerSearch({
    mmsi: p.mmsi ?? undefined,
    lat: p.view ? Number(p.view.lat.toFixed(3)) : undefined,
    lon: p.view ? Number(p.view.lon.toFixed(3)) : undefined,
    z: p.view?.z,
    pipeline_id: p.pipelineId ?? undefined,
    kind, segment, region, flag, foc, shadow,
    hide: [...p.hidden].sort().join(','),
  })
}

export function filtersFromSearch(s: TrackerSearch): VesselFilters {
  const { kind, segment, region, flag, foc, shadow } = s
  return { kind, segment, region, flag, foc, shadow }
}

export function hiddenFromSearch(s: TrackerSearch): Set<string> {
  return new Set((s.hide ?? '').split(',').filter((k) => k.includes('/')))
}
