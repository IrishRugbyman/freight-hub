// Presentation logic for the daily brief (/brief). Pure, no React, unit-tested by brief.test.ts.
//
// The backend ranks and gates; this only decides how a stored item reads. Two rules matter:
// a coverage-suppressed item is never worded as a move, and a value the backend withheld
// (null) is never shown as a number.

import type { BriefItem } from './api'
import { regionLabel } from './regions'
import { parseUtc } from './time'

export interface BriefGroups {
  signals: BriefItem[]
  normal: BriefItem[]
  unjudged: BriefItem[]
  suppressed: BriefItem[]
}

/** Split ranked items by status, keeping the backend's rank order inside each group. */
export function groupItems(items: BriefItem[]): BriefGroups {
  const g: BriefGroups = { signals: [], normal: [], unjudged: [], suppressed: [] }
  for (const i of items) {
    if (i.status === 'signal') g.signals.push(i)
    else if (i.status === 'normal') g.normal.push(i)
    else if (i.status === 'coverage') g.suppressed.push(i)
    else g.unjudged.push(i)
  }
  return g
}

const KIND_NOUN: Record<string, string> = {
  transits: 'transits',
  queue: 'anchorage queue',
  laden_share: 'laden share',
}

/** Headline for an item: "Strait of Hormuz transits", "Rotterdam anchorage queue", "Reroutes". */
export function itemTitle(item: BriefItem): string {
  const noun = KIND_NOUN[item.kind]
  return noun ? `${regionLabel(item.key)} ${noun}` : item.label
}

/** Unit-aware value: a share as a percentage, a count as an integer, a mean to one decimal. */
export function formatValue(kind: string, v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '-'
  if (kind === 'laden_share') return `${(v * 100).toFixed(1)}%`
  if (kind === 'queue') return v.toFixed(1)
  return Math.round(v).toLocaleString('en-US')
}

/** Signed raw delta ("-16", "+4.2", "+11.4 pp"); null gives "-". */
export function formatDelta(kind: string, d: number | null | undefined): string {
  if (d == null || !Number.isFinite(d)) return '-'
  const sign = d > 0 ? '+' : d < 0 ? '-' : ''
  const a = Math.abs(d)
  if (kind === 'laden_share') return `${sign}${(a * 100).toFixed(1)} pp`
  if (kind === 'queue') return `${sign}${a.toFixed(1)}`
  return `${sign}${Math.round(a).toLocaleString('en-US')}`
}

/** Robust z-score, signed, one decimal; null gives "-". */
export function formatZ(z: number | null | undefined): string {
  if (z == null || !Number.isFinite(z)) return '-'
  return `${z > 0 ? '+' : z < 0 ? '-' : ''}${Math.abs(z).toFixed(1)}`
}

/** One line of what the baseline was: "median 20, 28 days". */
export function baselineText(item: BriefItem): string {
  if (item.baseline_median == null) return 'no baseline'
  const days = item.n_baseline === 1 ? '1 day' : `${item.n_baseline} days`
  return `median ${formatValue(item.kind, item.baseline_median)}, ${days}`
}

export interface BriefAge {
  text: string
  stale: boolean
}

/**
 * How old the brief is. The hourly job refreshes it, so more than `maxHours` old means the batch
 * is behind (or the AIS feed has stopped advancing the watermark): say so, do not present it as
 * current. Null or unparsable as_of is stale.
 */
export function briefAge(asOf: string | null | undefined, now: Date = new Date(), maxHours = 3): BriefAge {
  const d = parseUtc(asOf)
  if (!d) return { text: 'age unknown', stale: true }
  const mins = Math.max(0, Math.round((now.getTime() - d.getTime()) / 60_000))
  const text =
    mins < 90 ? `${mins} min ago` : mins < 48 * 60 ? `${Math.round(mins / 60)} h ago` : `${Math.round(mins / 1440)} days ago`
  return { text, stale: mins > maxHours * 60 }
}

/** Short text for the standing sentence under a signal: direction and magnitude. */
export function signalSentence(item: BriefItem): string {
  const dir = item.direction === 'down' ? 'below' : 'above'
  return `${formatValue(item.kind, item.value)} against a usual ${formatValue(item.kind, item.baseline_median)}: ${formatDelta(item.kind, item.delta)}, ${dir} baseline`
}
