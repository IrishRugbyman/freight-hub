/**
 * Display names for the backend's snake_case region ids (chokepoint boxes and AIS zones).
 * One map for the whole UI: never show a raw id such as "ara" or "laconian_gulf".
 * `short` is for tight chart axes and chips; `label` is the full name everywhere else.
 */
interface RegionName {
  label: string
  short: string
}

const R = (label: string, short = label): RegionName => ({ label, short })

export const REGION_NAMES: Record<string, RegionName> = {
  ara: R('ARA (Amsterdam-Rotterdam-Antwerp)', 'ARA'),
  arab_gulf: R('Arab Gulf'),
  bab_el_mandeb: R('Bab el-Mandeb'),
  bosphorus_dardanelles: R('Bosphorus and Dardanelles', 'Turkish Straits'),
  brazil_tubarao: R('Brazil (Tubarao)', 'Tubarao'),
  cape_good_hope: R('Cape of Good Hope', 'C. Good Hope'),
  corsica: R('Corsica (Mediterranean)', 'Corsica'),
  dover_channel: R('Dover Strait and English Channel', 'Dover'),
  east_kalimantan: R('East Kalimantan', 'E. Kalimantan'),
  gibraltar: R('Strait of Gibraltar', 'Gibraltar'),
  hormuz: R('Strait of Hormuz', 'Hormuz'),
  japan_korea: R('Japan and Korea', 'Japan/Korea'),
  laconian_gulf: R('Laconian Gulf (Greece)', 'Laconian Gulf'),
  north_china: R('North China', 'N. China'),
  panama: R('Panama Canal', 'Panama'),
  primorsk_baltic: R('Primorsk (Baltic)', 'Baltic'),
  saldanha_richards_bay: R('South Africa (Saldanha and Richards Bay)', 'S. Africa'),
  santos_paranagua: R('Santos and Paranagua (Brazil)', 'Santos'),
  singapore_malacca: R('Singapore and Malacca Strait', 'Sing/Malacca'),
  skaw_danish_straits: R('Skaw and Danish Straits', 'Danish Straits'),
  suez: R('Suez Canal', 'Suez'),
  taiwan_strait: R('Taiwan Strait'),
  uk_north_sea: R('UK North Sea', 'UK N. Sea'),
  us_east_coast: R('US East Coast', 'US East'),
  us_gulf: R('US Gulf'),
  us_pacific_nw: R('US Pacific Northwest', 'US Pacific NW'),
  west_africa: R('West Africa', 'W. Africa'),
  west_australia_pilbara: R('Western Australia (Pilbara)', 'Pilbara'),
  west_india: R('West India', 'W. India'),
  // Older ids that still appear in some stored analytics rows.
  black_sea: R('Black Sea'),
  brazil: R('Brazil'),
  australia: R('Australia'),
  east_africa: R('East Africa', 'E. Africa'),
  med: R('Mediterranean', 'Med'),
  north_sea: R('North Sea', 'N. Sea'),
  us_west_coast: R('US West Coast', 'US West'),
  unknown: R('Unknown', '?'),
}

/** Title-case an id we have no entry for ("some_new_zone" -> "Some New Zone"). */
function fallback(id: string): string {
  return id
    .replace(/_/g, ' ')
    .trim()
    .replace(/\b\w/g, (c) => c.toUpperCase())
}

/** Full display name for a region id; null/undefined/empty gives "". */
export function regionLabel(id: string | null | undefined): string {
  if (!id) return ''
  return REGION_NAMES[id]?.label ?? fallback(id)
}

/** Compact name for chart axes and chips. */
export function regionShort(id: string | null | undefined): string {
  if (!id) return ''
  return REGION_NAMES[id]?.short ?? fallback(id)
}
