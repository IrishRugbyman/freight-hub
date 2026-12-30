// Presentation logic for the /eta page (pure, no React, unit-tested): how an ETA target is
// named, which state the live ledger is in, and how the out-of-time table is read.

import { regionLabel } from './regions'
import type { EtaGateCase, EtaGateResponse, EtaLedgerResponse, EtaOotComparison, EtaOotResponse, EtaOotRow } from './api'

/**
 * Display name for an ETA target. The target table stores curated names for real ports
 * ("Rotterdam") but the raw id tail for zones and chokepoints ("hormuz", "arab_gulf_north"),
 * so a name that is just the lowercase id tail goes through the region map, which knows
 * "Strait of Hormuz" and title-cases the rest.
 */
export function etaTargetLabel(targetId: string, targetName: string | null | undefined): string {
  const tail = targetId.includes(':') ? targetId.slice(targetId.indexOf(':') + 1) : targetId
  const name = (targetName ?? '').trim()
  if (name && !/^[a-z0-9_]+$/.test(name)) return name
  return regionLabel(name || tail) || targetId
}

/** The serving model as the reader sees it. */
export function etaMethodLabel(method: string): string {
  if (method === 'ml') return 'ML'
  if (method === 'physics') return 'Physics'
  if (method === 'naive') return 'Distance / speed'
  return method
}

/**
 * The chance of arrival as shown. Never "0%" or "100%", and nothing above 90% is told apart:
 * on unseen nights, calls stated above 90% arrived 85% of the time.
 */
export function formatChance(p: number | null | undefined): string {
  if (p == null) return '-'
  if (p < 0.01) return '<1%'
  if (p > 0.9) return '>90%'
  return `${Math.round(p * 100)}%`
}

export function chanceClass(p: number | null | undefined): string {
  if (p == null) return 'text-muted-foreground/60'
  if (p >= 0.5) return 'text-foreground font-semibold'
  if (p >= 0.1) return 'text-foreground/80'
  return 'text-muted-foreground'
}

/** From this chance on, an arrival is called likely: the list opens on those. */
export const LIKELY = 0.5

/** Filters of the live list, as a shared link carries them. Defaults are left out. */
export interface EtaSearch {
  to?: 'port' | 'chokepoint' | 'destination'
  model?: 'ml' | 'physics' | 'naive'
  chance?: '0.1' | 'any'
}

const oneOf = <T extends string>(v: unknown, allowed: readonly T[]): T | undefined =>
  allowed.find((a) => a === String(v)) // the router reads ?chance=0.1 as a number

/** Keeps only known values: the address bar is user input. */
export function parseEtaSearch(s: Record<string, unknown>): EtaSearch {
  return {
    to: oneOf(s.to, ['port', 'chokepoint', 'destination']),
    model: oneOf(s.model, ['ml', 'physics', 'naive']),
    chance: oneOf(s.chance, ['0.1', 'any']),
  }
}

/** Lowest chance asked of the API for a filter; the list opens on likely arrivals. */
export function minChance(chance: EtaSearch['chance']): string {
  return chance === 'any' ? '0' : (chance ?? String(LIKELY))
}

/** The cases of the gate as a kind x lead grid, in reading order. */
export const GATE_KINDS = [
  ['reported_destination', 'Port the crew reported'],
  ['candidate', 'Port guessed from its course'],
  ['passage', 'Strait or canal passage'],
] as const
export const GATE_LEADS = ['0-6h', '6-12h', '12-24h', '24-48h', '48h+'] as const

export function gateCase(gate: EtaGateResponse | undefined, kind: string, lead: string) {
  return gate?.cases.find((c) => c.call_kind === kind && c.lead === lead)
}

/** "mean error -3.1h (-4.5 to -1.8)": the model against distance / speed on the same calls. */
export function gateEvidence(c: EtaGateCase | undefined): string {
  if (!c) return 'no arrivals yet'
  if (c.mean_diff_h == null || c.ci_lo == null || c.ci_hi == null) return `${c.n} arrivals, too few to test`
  return `${formatSigned(c.mean_diff_h)} (${c.ci_lo.toFixed(1)} to ${c.ci_hi.toFixed(1)}), ${c.n} arrivals`
}

export type LedgerState = 'unavailable' | 'empty' | 'pending' | 'scoring'

/**
 * Where the live ledger is in its life. `empty`: nothing logged yet. `pending`: calls are
 * logged but no vessel has arrived to score them. `scoring`: at least one arrived call.
 */
export function ledgerState(l: EtaLedgerResponse | undefined | null): LedgerState {
  if (!l || !l.available) return 'unavailable'
  if (l.n_issued === 0) return 'empty'
  if (l.n_arrived === 0) return 'pending'
  return 'scoring'
}

/** Models in the order the out-of-time table reads them: baseline first, the served blend last. */
export const OOT_MODEL_ORDER = ['naive', 'naive+route', 'physics_v1', 'ml_routed', 'served'] as const

export const OOT_MODEL_META: Record<string, { label: string; hex: string; hint: string }> = {
  naive: { label: 'Naive', hex: '#a1a1aa', hint: 'Great-circle distance over current speed' },
  'naive+route': { label: '+ Sea route', hex: '#fbbf24', hint: 'Sea-route distance over current speed' },
  physics_v1: { label: 'Physics', hex: '#38bdf8', hint: 'Route, speed, canal staging; the fallback model' },
  ml_routed: {
    label: 'ML, scoreboard',
    hex: '#c4b5fd',
    hint: 'The scoreboard’s ML row: ML in every cell, the default target where none was promoted',
  },
  served: {
    label: 'ML, as served',
    hex: '#a78bfa',
    hint: 'What a user is served: ML only in the cells it won, physics everywhere else',
  },
}

/** The published row for a model in a slice, or undefined when withheld or absent. */
export function ootRow(
  oot: EtaOotResponse | undefined,
  model: string,
  leadBucket: string,
  targetType: string,
  basis: 'actual' | 'predicted' = 'actual',
): EtaOotRow | undefined {
  const lead = leadBucket === 'all' ? 'all' : leadBucket
  return oot?.rows.find(
    (r) =>
      r.model === model &&
      r.lead_bucket === lead &&
      r.target_type === targetType &&
      r.lead_basis === (lead === 'all' ? 'all' : basis),
  )
}

export function ootComparison(
  oot: EtaOotResponse | undefined,
  model: string,
  baseline: string,
  leadBucket: string,
  targetType: string,
): EtaOotComparison | undefined {
  return oot?.comparisons.find(
    (c) =>
      c.model === model &&
      c.baseline === baseline &&
      c.lead_bucket === leadBucket &&
      c.target_type === targetType,
  )
}

/** "12.1h" for a median with its 95% interval, "12.1h (11.8-12.4)". Null when withheld. */
export function formatMedianCi(r: EtaOotRow | undefined): string {
  if (!r || !r.published || r.med_abs_err_h == null) return '-'
  const v = `${r.med_abs_err_h.toFixed(1)}h`
  if (r.med_ci_lo == null || r.med_ci_hi == null) return v
  return `${v} (${r.med_ci_lo.toFixed(1)}-${r.med_ci_hi.toFixed(1)})`
}

/**
 * Whether a paired difference in median |err| is distinguishable from zero. The interval is
 * a voyage-clustered bootstrap, so excluding zero is evidence about voyages, not about rows.
 */
export function differenceVerdict(c: EtaOotComparison | undefined): 'better' | 'worse' | 'tie' | null {
  if (!c || c.ci_lo == null || c.ci_hi == null) return null
  if (c.ci_hi < 0) return 'better'
  if (c.ci_lo > 0) return 'worse'
  return 'tie'
}

/** "-17.1h" / "+0.4h" with the sign always shown. */
export function formatSigned(h: number | null | undefined): string {
  if (h == null || !Number.isFinite(h)) return '-'
  const r = Math.round(h * 10) / 10 || 0 // `|| 0` turns -0 into 0
  return `${r > 0 ? '+' : ''}${r.toFixed(1)}h`
}

/** Look up an in-sample scoreboard figure (target_type all, actual-lead basis). */
export function inSampleMedian(oot: EtaOotResponse | undefined, model: string, leadBucket: string) {
  return oot?.in_sample?.rows.find((r) => r.model === model && r.lead_bucket === leadBucket)
    ?.med_abs_err_h
}
