// Absolute-time presentation, always in explicit UTC (pure, no React, unit-tested).
//
// Why a module of its own: the backend serves naive timestamps ("2026-11-02T00:29:53", no
// zone) that are UTC. `new Date(naive)` reads them as the viewer's LOCAL time, and
// `toLocaleString()` then prints local time with no zone, so the same vessel showed a
// different ETA to each viewer and nothing said which clock it was. Everything here parses a
// zone-less string as UTC and prints with UTC getters, so the output does not depend on the
// viewer's time zone or on a DST change in it.

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

const HAS_ZONE = /(?:Z|[+-]\d{2}(?::?\d{2})?)$/i

export interface FormatUtcOptions {
  /** Clock used to decide whether the year is shown. Defaults to the current time. */
  now?: Date
  /** Append " UTC" (default true). Turn off only where the column header already says UTC. */
  suffix?: boolean
  /** Include the HH:MM part (default true). */
  withTime?: boolean
}

/**
 * Parse a backend timestamp as an instant. A string with no zone designator is UTC; one with
 * "Z" or an offset keeps it. Returns null for null, empty or unparsable input.
 */
export function parseUtc(ts: string | number | Date | null | undefined): Date | null {
  if (ts == null || ts === '') return null
  let d: Date
  if (ts instanceof Date) {
    d = ts
  } else if (typeof ts === 'number') {
    d = new Date(ts)
  } else {
    const s = ts.trim().replace(' ', 'T')
    // A bare date-time with no zone is UTC; a bare date ("2026-11-02") already parses as UTC.
    d = new Date(HAS_ZONE.test(s) || !s.includes('T') ? s : `${s}Z`)
  }
  return Number.isNaN(d.getTime()) ? null : d
}

const pad2 = (n: number) => String(n).padStart(2, '0')

/**
 * "2 Nov 00:23 UTC". The year is added ("2 Nov 2025 00:23 UTC") only when it differs from
 * the current UTC year, so recent times stay short and old or far-future ones are not
 * ambiguous. Unparsable input gives "-".
 */
export function formatUtc(
  ts: string | number | Date | null | undefined,
  opts: FormatUtcOptions = {},
): string {
  const d = parseUtc(ts)
  if (!d) return '-'
  const { now = new Date(), suffix = true, withTime = true } = opts
  const year = d.getUTCFullYear() !== now.getUTCFullYear() ? ` ${d.getUTCFullYear()}` : ''
  const date = `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}${year}`
  if (!withTime) return date
  return `${date} ${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}${suffix ? ' UTC' : ''}`
}

/** "00:23 UTC" (time of day only). */
export function formatUtcTime(
  ts: string | number | Date | null | undefined,
  opts: { suffix?: boolean } = {},
): string {
  const d = parseUtc(ts)
  if (!d) return '-'
  const t = `${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`
  return opts.suffix === false ? t : `${t} UTC`
}

/**
 * AIS-reported ETAs arrive as "MM-DD HH:MM" in UTC with no year. The year is inferred as the
 * one that puts the date nearest to `now` (a "01-05" reported in late December is next
 * January). Returns "-" for anything that is not that shape.
 */
export function formatAisEta(raw: string | null | undefined, now: Date = new Date()): string {
  if (!raw) return '-'
  const m = /^(\d{2})-(\d{2})[ T](\d{2}):(\d{2})$/.exec(raw.trim())
  if (!m) return raw
  const [month, day, hour, minute] = m.slice(1).map(Number)
  if (month < 1 || month > 12 || day < 1 || day > 31 || hour > 23 || minute > 59) return raw
  const y = now.getUTCFullYear()
  const candidates = [y - 1, y, y + 1]
    .map((yy) => new Date(Date.UTC(yy, month - 1, day, hour, minute)))
    // Date.UTC rolls 31 Feb over to March; drop candidates whose day changed.
    .filter((d) => d.getUTCDate() === day)
  if (!candidates.length) return raw
  const best = candidates.reduce((a, b) =>
    Math.abs(a.getTime() - now.getTime()) <= Math.abs(b.getTime() - now.getTime()) ? a : b,
  )
  return formatUtc(best, { now })
}
