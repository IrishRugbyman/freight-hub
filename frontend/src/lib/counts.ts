// Wording for the vessel counts shown on different pages (pure, unit-tested).
//
// The hub shows four different "number of vessels", each with its own population. They are all
// right and none is the others' subset by accident, so every place that shows one says which:
//
//   home      meta.total_tracked        AIS fix in the last STALE_HOURS (3 h), every size
//   tracker   /api/vessels, filtered    AIS fix in the last VISIBLE_HOURS (24 h), then the
//                                       Ocean-going / Hide-dark toggles
//   analytics market-summary.total_fleet  fix in the last 3 h, Small segment excluded
//   fleet     /api/fleet total          Equasis registry rows, live or not

export const DEFAULT_STALE_HOURS = 3
export const DEFAULT_VISIBLE_HOURS = 24

/** Short qualifier for the home-page "N vessels tracked" pill. */
export function homeCountQualifier(staleHours: number = DEFAULT_STALE_HOURS): string {
  return `AIS position received in the last ${staleHours} h, all vessel sizes`
}

/** Qualifier for the analytics KPI that counts the ocean-going live fleet. */
export function analyticsCountQualifier(staleHours: number = DEFAULT_STALE_HOURS): string {
  return `reporting in the last ${staleHours} h, ocean-going only (Small segment excluded)`
}

/** Qualifier for the fleet-registry total. */
export const REGISTRY_COUNT_QUALIFIER =
  'in the Equasis registry, whether or not they are currently transmitting AIS'

export interface TrackerCountInput {
  /** Vessels left after every filter. */
  shown: number
  /** How many of those have transmitted within the stale window. */
  reportingNow: number
  oceanOnly: boolean
  hideStale: boolean
  staleHours?: number
  visibleHours?: number
}

/**
 * Text for the tracker status strip, e.g.
 * "3,145 ocean-going vessels seen in the last 24 h (1,443 reporting in the last 3 h)".
 */
export function trackerCountLabel(c: TrackerCountInput): string {
  const stale = c.staleHours ?? DEFAULT_STALE_HOURS
  const visible = c.visibleHours ?? DEFAULT_VISIBLE_HOURS
  const noun = `${c.oceanOnly ? 'ocean-going ' : ''}${c.shown === 1 ? 'vessel' : 'vessels'}`
  const n = c.shown.toLocaleString('en-US')
  if (c.hideStale) return `${n} ${noun} reporting in the last ${stale} h`
  if (c.reportingNow >= c.shown) return `${n} ${noun} seen in the last ${visible} h`
  return (
    `${n} ${noun} seen in the last ${visible} h ` +
    `(${c.reportingNow.toLocaleString('en-US')} reporting in the last ${stale} h)`
  )
}
