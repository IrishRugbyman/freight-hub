// Pure logic of the pipelines page: address, search, filters, labels. Unit-tested.
import type { PipelineEvent, PipelineSegment } from './api'
import { pipelineStage, type PipelineStage } from './pipelineStatus'
import { decodeLine } from './polyline'

// Shorter or more usual than the browser's own names.
const COUNTRY: Record<string, string> = {
  AE: 'UAE', BA: 'Bosnia', CD: 'DR Congo', CG: 'Congo', CI: 'Ivory Coast', GB: 'UK', HK: 'Hong Kong', MM: 'Myanmar',
  PS: 'Palestine', TR: 'Turkey', TT: 'Trinidad and Tobago', US: 'USA',
}
const REGIONS = new Intl.DisplayNames('en', { type: 'region', fallback: 'code' })

/** Other names people type for a country. */
const COUNTRY_ALIAS: Record<string, string> = {
  US: 'United States America', GB: 'United Kingdom Great Britain', AE: 'United Arab Emirates',
  CZ: 'Czech Republic', TR: 'Turkiye', CI: "Cote d'Ivoire", MM: 'Burma',
}

export function countryName(iso2: string): string {
  const code = iso2?.toUpperCase() ?? ''
  return COUNTRY[code] ?? (/^[A-Z]{2}$/.test(code) ? REGIONS.of(code) ?? code : iso2)
}

/** Where a pipeline runs. Global Energy Monitor lists countries in no order, so no arrow there. */
export function placesLabel(p: PipelineSegment): string {
  const via = p.transit_countries.map(countryName)
  const [from, to] = [countryName(p.from_country), countryName(p.to_country)]
  if (p.from_country === p.to_country && via.length === 0) return from
  if (p.data_source === 'gem') return [from, ...via, to].join(', ')
  return `${from}${from === to ? '' : ` → ${to}`}${via.length ? ` via ${via.join(', ')}` : ''}`
}

// --- Address ----------------------------------------------------------------

export type CommodityFilter = 'all' | 'oil' | 'gas'
export const STAGES = ['disrupted', 'flowing', 'building', 'planned', 'closed'] as const
export type StateFilter = 'all' | (typeof STAGES)[number]

/** What a shared link carries. Defaults are left out so a plain visit keeps a plain address. */
export interface PipelineSearch {
  id?: string
  q?: string
  type?: 'oil' | 'gas'
  status?: (typeof STAGES)[number]
  view?: 'events'
}

/** Keeps only well-formed values: the address bar is user input. */
export function parsePipelineSearch(s: Record<string, unknown>): PipelineSearch {
  // The router reads ?q=3 as a number.
  const text = (v: unknown) => (typeof v === 'string' || typeof v === 'number' ? String(v) || undefined : undefined)
  return {
    id: text(s.id),
    q: text(s.q),
    type: s.type === 'oil' || s.type === 'gas' ? s.type : undefined,
    status: STAGES.find((x) => x === s.status),
    view: s.view === 'events' ? 'events' : undefined,
  }
}

/** The pipeline a link points to, also when its record was folded into another one. */
export function findPipeline(pipelines: PipelineSegment[], id: string | undefined): PipelineSegment | null {
  if (!id) return null
  return pipelines.find((p) => p.id === id || p.merged_ids.includes(id)) ?? null
}

// --- Search and filters -----------------------------------------------------

/** Lower case, no accents, every dash and sign a space: "Kirkuk–Ceyhan" = "kirkuk ceyhan". */
export function normalise(s: string): string {
  return s
    .normalize('NFD')
    .replace(/\p{M}/gu, '')
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, ' ')
    .trim()
}

interface SearchText {
  /** Name, operator and owner: matched anywhere, also written in one word ("nordstream"). */
  names: string
  squeezed: string
  /** Countries: matched from the start of a word, so "oman" does not find Romania. */
  places: string
}

const searchTexts = new WeakMap<PipelineSegment, SearchText>()

function searchText(p: PipelineSegment): SearchText {
  let t = searchTexts.get(p)
  if (!t) {
    const names = normalise([p.name, ...p.also_listed_as, p.operator, p.owner].filter(Boolean).join(' '))
    const codes = [p.from_country, ...p.transit_countries, p.to_country]
    const places = normalise(codes.map((c) => `${countryName(c)} ${COUNTRY_ALIAS[c] ?? ''}`).join(' '))
    t = { names, squeezed: names.replaceAll(' ', ''), places: ` ${places}` }
    searchTexts.set(p, t)
  }
  return t
}

/** Every word typed has to be found in the names or the countries. */
export function matchesQuery(p: PipelineSegment, query: string): boolean {
  const words = normalise(query).split(' ').filter(Boolean)
  if (words.length === 0) return true
  const t = searchText(p)
  return words.every((w) => t.names.includes(w) || t.squeezed.includes(w) || t.places.includes(` ${w}`))
}

export function isDisrupted(p: PipelineSegment): boolean {
  return pipelineStage(p) === 'disrupted'
}

export function countStages(pipelines: PipelineSegment[]): Record<PipelineStage, number> {
  const n = { disrupted: 0, flowing: 0, building: 0, planned: 0, closed: 0, unknown: 0 }
  for (const p of pipelines) n[pipelineStage(p)]++
  return n
}

export function filterPipelines(
  pipelines: PipelineSegment[],
  f: { q: string; type: CommodityFilter; status: StateFilter },
): PipelineSegment[] {
  return pipelines.filter(
    (p) =>
      (f.type === 'all' || p.commodity === f.type) &&
      (f.status === 'all' || pipelineStage(p) === f.status) &&
      matchesQuery(p, f.q),
  )
}

// --- Labels -----------------------------------------------------------------

const trim = (n: number, digits: number) => String(Number(n.toFixed(digits)))

/** Oil in million barrels a day, small lines in thousands: 0.024 is "24 kb/d", not "0.0". */
export function oilRate(mbd: number): string {
  return mbd < 0.1 ? `${trim(mbd * 1000, 0)} kb/d` : `${trim(mbd, 2)} mb/d`
}

export function capacityLabel(p: PipelineSegment): string {
  if (p.commodity === 'oil') return p.capacity_mbd ? oilRate(p.capacity_mbd) : ''
  if (p.capacity_bcfd) return `${trim(p.capacity_bcfd, 2)} Bcf/d`
  return p.capacity_bcm_yr ? `${trim(p.capacity_bcm_yr, 1)} bcm/yr` : ''
}

export function lengthLabel(p: PipelineSegment): string {
  return p.length_km ? `${Math.round(p.length_km).toLocaleString('en-US')} km` : ''
}

/** "24 Jun 2024"; the source's dates are calendar days, so no time zone is applied. */
export function dayLabel(iso: string): string {
  return new Date(`${iso.slice(0, 10)}T00:00:00Z`).toLocaleDateString('en-GB', {
    day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC',
  })
}

export function eventPeriod(e: PipelineEvent): string {
  return e.end ? `${dayLabel(e.start)} to ${dayLabel(e.end)}` : `Since ${dayLabel(e.start)}, still open`
}

export function eventSize(e: PipelineEvent): string {
  if (e.capacity_bcm_yr) return `${trim(e.capacity_bcm_yr, 1)} bcm/yr affected`
  return e.capacity_mbd ? `${oilRate(e.capacity_mbd)} affected` : ''
}

export function hasOpenEvent(p: PipelineSegment): boolean {
  return p.events.some((e) => !e.end)
}

/** Contract state worth showing; the source leaves most lines unknown. */
export function contractLabel(state: string | null): string {
  if (!state) return ''
  return state.charAt(0).toUpperCase() + state.slice(1).replaceAll('_', ' ')
}

export function routeNote(p: PipelineSegment): string {
  const by = p.route_source ? ` (${p.route_source})` : ''
  if (p.geometry === 'route') return `Mapped, approximate${by}`
  if (p.geometry === 'sketch') return `Rough: a few points, or only a part${by}`
  if (p.geometry === 'straight') return 'Unknown: drawn straight between its two ends'
  if (p.geometry === 'site') return 'Storage site, shown as a point'
  return 'No position on record'
}

/** 1 bcm of gas is about 10.55 TWh, so this is a rounded yearly pace, not a measurement. */
export function yearlyPaceBcm(gwhPerDay: number): number {
  return (Math.abs(gwhPerDay) * 365) / 10_550
}

export function flowLabel(gwhPerDay: number): string {
  if (Math.abs(gwhPerDay) < 0.05) return 'No flow'
  const n = `${trim(Math.abs(gwhPerDay), Math.abs(gwhPerDay) < 10 ? 1 : 0)} GWh/d`
  return gwhPerDay < 0 ? `${n} in reverse` : n
}

// --- Events -----------------------------------------------------------------

export interface TimelineItem {
  pipeline: PipelineSegment
  event: PipelineEvent
}

/** Events of these pipelines by the year they began, newest first. */
export function eventsByYear(pipelines: PipelineSegment[]): { year: string; items: TimelineItem[] }[] {
  const items = pipelines
    .flatMap((pipeline) => pipeline.events.map((event) => ({ pipeline, event })))
    .sort((a, b) => b.event.start.localeCompare(a.event.start))
  const years: { year: string; items: TimelineItem[] }[] = []
  for (const item of items) {
    const year = item.event.start.slice(0, 4)
    if (years.at(-1)?.year !== year) years.push({ year, items: [] })
    years.at(-1)!.items.push(item)
  }
  return years
}

// --- Geometry ---------------------------------------------------------------

/** Lines to draw. A storage site is one line of one point; no position is no line. */
export function pipelineLatLngs(p: PipelineSegment): [number, number][][] {
  if (p.site) return [[p.site as [number, number]]]
  return p.route?.map(decodeLine) ?? []
}
