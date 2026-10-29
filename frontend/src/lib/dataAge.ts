// Data-age labels: how old the *data* behind a surface is, not when it was computed.
// Pure, no React - unit-tested by dataAge.test.ts.
//
// A page recomputed every hour from a series that stopped updating is still stale.
// Every research surface states the date of its newest input through this helper.

const DAY_MS = 86_400_000

/** Whole calendar days from an ISO date (YYYY-MM-DD) to `today`, in UTC. Null if unparseable. */
export function daysBehind(asOf: string | null | undefined, today: Date = new Date()): number | null {
  if (!asOf) return null
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(asOf)
  if (!m) return null
  const then = Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
  const now = Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate())
  return Math.round((now - then) / DAY_MS)
}

export interface DataAge {
  text: string
  stale: boolean
}

/**
 * Label for a surface whose newest input is `asOf`, expected to be at most `maxDays` old.
 * Missing dates are stale: a surface that cannot say how old it is cannot claim to be current.
 */
export function dataAge(
  asOf: string | null | undefined,
  maxDays: number,
  today: Date = new Date(),
): DataAge {
  const d = daysBehind(asOf, today)
  if (d == null) return { text: 'data date unknown', stale: true }
  if (d <= 0) return { text: `data as of ${asOf!.slice(0, 10)} (today)`, stale: false }
  const ago = d === 1 ? '1 day ago' : `${d} days ago`
  return { text: `data as of ${asOf!.slice(0, 10)}, ${ago}`, stale: d > maxDays }
}
