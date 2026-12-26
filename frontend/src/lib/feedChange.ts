/**
 * The ship feed changed on 24 December 2026 (aisstream.io to Open Waters). The new one hears other
 * places, so counts before and after that date do not compare. The backend's `common.FEED_SINCE`
 * holds the same date.
 */
import { regionLabel } from './regions'

/** ISO day of the change, as charts label it. */
export const FEED_CHANGED_ON = '2026-12-24'
/** The same day, as text names it. */
export const FEED_CHANGED_LABEL = '24 December 2026'

/** The longest window a chart offers: after that, no chart mixes the two feeds. */
const NOTE_DAYS = 90

/** Regions the old feed heard on most hours of 12 to 18 December 2026. */
const HEARD_BEFORE = new Set([
  'ara', 'bosphorus_dardanelles', 'brazil_tubarao', 'cape_good_hope', 'corsica', 'dover_channel',
  'gibraltar', 'japan_korea', 'laconian_gulf', 'panama', 'primorsk_baltic', 'saldanha_richards_bay',
  'santos_paranagua', 'singapore_malacca', 'skaw_danish_straits', 'suez', 'taiwan_strait',
  'uk_north_sea', 'us_east_coast', 'us_gulf', 'us_pacific_nw', 'west_africa',
])

/** Names of the regions that the old feed heard and the current one does not. */
export function lostRegions(regions: { region: string; has_coverage: boolean }[]): string[] {
  return regions
    .filter((r) => HEARD_BEFORE.has(r.region) && !r.has_coverage)
    .map((r) => regionLabel(r.region))
    .sort((a, b) => a.localeCompare(b))
}

/** Whether some chart or baseline can still reach back to the old feed. */
export function feedNoteDue(now: Date = new Date()): boolean {
  return now.getTime() < Date.parse(FEED_CHANGED_ON) + NOTE_DAYS * 86_400_000
}
