// How a ship is drawn on the map and named in tooltips (pure, unit-tested).
import type { MapVessel } from '@/lib/api'
import { colorFor } from '@/lib/segments'

type Motion = { nav_status?: number | null; sog?: number | null }

/** At anchor, moored, or reporting a speed too low to be sailing. Unknown speed is not stopped. */
export function isStopped(v: Motion): boolean {
  return v.nav_status === 1 || v.nav_status === 5 || (v.sog != null && v.sog < 0.3)
}

export interface MarkerLook {
  shape: 'silent' | 'stopped' | 'moving'
  color: string
  /** Degrees clockwise from north; 0 unless moving. */
  course: number
  /** Changes whenever the marker has to be redrawn, and only then. */
  key: string
}

export function markerLook(v: MapVessel): MarkerLook {
  const shape = v.stale ? 'silent' : isStopped(v) ? 'stopped' : 'moving'
  const color = shape === 'silent' ? '#9ca3af' : colorFor(v.kind, v.segment)
  const course = shape === 'moving' ? Math.round(v.heading ?? v.cog ?? 0) : 0
  return { shape, color, course, key: `${shape}|${color}|${course}` }
}

/** Lines of the hover label: name, then size and what the ship is doing. */
export function hoverLines(v: MapVessel): [string, string] {
  const type = [v.segment, v.kind === 'tanker' ? 'tanker' : 'bulk'].filter(Boolean).join(' ')
  const doing = v.stale
    ? 'not heard lately'
    : isStopped(v)
      ? 'stopped'
      : v.sog != null
        ? `${v.sog.toFixed(1)} kn`
        : 'underway'
  return [v.name || `MMSI ${v.mmsi}`, `${type} · ${doing}`]
}

/** Ship names are typed by crews and arrive over the air: escape them before building HTML. */
export function escapeHtml(s: string): string {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

export function hoverHtml(v: MapVessel): string {
  const [name, detail] = hoverLines(v)
  return `<strong>${escapeHtml(name)}</strong><br/>${escapeHtml(detail)}`
}

/** Key of a legend row. Segment names repeat across kinds, so the kind is part of it. */
export function classKey(v: { kind: string; segment?: string | null }): string {
  return `${v.kind}/${v.segment ?? 'Unknown'}`
}
