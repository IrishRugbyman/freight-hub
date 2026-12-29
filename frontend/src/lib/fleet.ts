// Pure logic of the fleet page: address, filters, sorting, wording. Unit-tested.
import type { FleetParams, FleetRow } from './api'
import { parseUtc } from './time'

/** What a shared link carries. Defaults are left out so a plain visit keeps a plain address. */
export interface FleetSearch extends FleetParams {
  /** IMO number of the open ship card. */
  ship?: number
}

/** The list opens on tankers + bulk carriers (the product); the visitor can widen it. */
export const DEFAULT_TYPES = 'tanker,bulk'

// The router reads ?q=9904766 as a number.
const text = (v: unknown) =>
  typeof v === 'string' || typeof v === 'number' ? String(v).trim() || undefined : undefined
const count = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : undefined)
const whole = (v: unknown) => (Number.isInteger(count(v)) ? (v as number) : undefined)
const yes = (v: unknown) => v === true || v === 'true' || undefined

/** Keeps only well-formed values: the address bar is user input. */
export function parseFleetSearch(s: Record<string, unknown>): FleetSearch {
  const types = text(s.types)
  return {
    ship: whole(s.ship),
    q: text(s.q),
    flag: text(s.flag),
    owner: text(s.owner),
    class_society: text(s.class_society),
    pi_club: text(s.pi_club),
    paris_mou: text(s.paris_mou),
    tokyo_mou: text(s.tokyo_mou),
    kind: text(s.kind),
    segment: text(s.segment),
    types: types === DEFAULT_TYPES ? undefined : types,
    built_min: whole(s.built_min),
    built_max: whole(s.built_max),
    dwt_min: whole(s.dwt_min),
    dwt_max: whole(s.dwt_max),
    detention_min: count(s.detention_min),
    risk_min: whole(s.risk_min),
    live_only: yes(s.live_only),
    ofac_only: yes(s.ofac_only),
    sort: text(s.sort),
    order: s.order === 'desc' || s.order === 'asc' ? s.order : undefined,
    page: whole(s.page) || undefined,
  }
}

/** The request behind the page: its address without the open card, with the default types. */
export function listParams({ ship: _ship, ...search }: FleetSearch): FleetParams {
  return { ...search, types: search.types ?? DEFAULT_TYPES }
}

/** Filters folded behind the "Filters" button on a desktop; a phone folds the others too. */
const FOLDED = [
  'paris_mou', 'tokyo_mou', 'detention_min', 'class_society', 'pi_club',
  'built_min', 'built_max', 'dwt_min', 'dwt_max',
] as const
const IN_THE_BAR = ['flag', 'owner', 'types', 'risk_min', 'live_only', 'ofac_only', 'kind', 'segment'] as const

const active = (s: FleetSearch, keys: readonly (keyof FleetSearch)[]) => keys.filter((k) => s[k] != null).length

/** Active filters a visitor cannot see while the panel is closed. */
export function hiddenFilterCount(s: FleetSearch, phone: boolean): number {
  return active(s, FOLDED) + (phone ? active(s, IN_THE_BAR) : 0)
}

export function hasFilters(s: FleetSearch): boolean {
  return active(s, ['q', ...FOLDED, ...IN_THE_BAR]) > 0
}

// Where the interesting end is the high one, the first click shows it.
const HIGH_FIRST = new Set(['dwt', 'risk_score', 'detention_rate_pct', 'last_heard'])

/** Sorting after a click on a column: its natural direction first, then the other one. */
export function nextSort(s: FleetSearch, col: string): Pick<FleetSearch, 'sort' | 'order'> {
  const first = HIGH_FIRST.has(col) ? 'desc' : 'asc'
  const { sort, order } = currentSort(s)
  if (sort !== col) return { sort: col, order: first }
  return { sort: col, order: order === 'asc' ? 'desc' : 'asc' }
}

export function currentSort(s: FleetSearch): { sort: string; order: 'asc' | 'desc' } {
  return { sort: s.sort ?? 'ship_name', order: s.order ?? 'asc' }
}

/**
 * "Live", or how long ago AIS last heard the ship. Only a live ship has an exact time: past a
 * day the stored one can be up to a day late, so the label never goes finer than days there.
 */
export function heardLabel(row: Pick<FleetRow, 'live' | 'last_heard'>, now: Date = new Date()): string {
  if (row.live) return 'Live'
  const heard = parseUtc(row.last_heard)
  if (!heard) return 'Never heard'
  const hours = (now.getTime() - heard.getTime()) / 3_600_000
  if (hours < 24) return `${Math.max(1, Math.round(hours))} h ago`
  const days = Math.round(hours / 24)
  if (days < 60) return `${days} d ago`
  return `${Math.round(days / 30.4)} months ago`
}

/** Equasis ship type, or what the ship says over AIS when there is no registry page. */
export function typeLabel(row: Pick<FleetRow, 'ship_type' | 'kind'>): string | null {
  if (row.ship_type) return row.ship_type.split('|').join(' / ')
  return row.kind === 'bulk' ? 'Cargo ship (AIS)' : row.kind === 'tanker' ? 'Tanker (AIS)' : null
}
