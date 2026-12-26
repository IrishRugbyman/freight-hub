/** Who the ship positions come from. Their terms require these credits wherever the data shows. */

/** The provider the collector uses, as named in messages to visitors. */
export const AIS_PROVIDER = 'Open Waters'
export const AIS_PROVIDER_URL = 'https://openwaters.io/ais/'

/** Credit in the corner of the ship map (Leaflet attribution, so HTML). */
export const AIS_MAP_CREDIT =
  `Ships: <a href="${AIS_PROVIDER_URL}" target="_blank" rel="noopener">${AIS_PROVIDER} AIS</a>` +
  ' and <a href="/#data-sources">its sources</a>'

interface CreditPart {
  text: string
  href?: string
}

/**
 * One line per upstream feed, worded as openwaters.io/ais/faq/license/ asks (read 2026-12-24).
 * AISHub is not listed because the collector drops its positions (market-data `ais/sources.py`).
 */
export const AIS_CREDITS: CreditPart[][] = [
  [
    { text: 'Contains information from the ' },
    { text: 'Open Waters AIS volunteer database', href: 'https://openwaters.io/ais/faq/license/' },
    { text: ', available under the ' },
    {
      text: 'Open Database License (ODbL) 1.0',
      href: 'https://opendatacommons.org/licenses/odbl/1-0/',
    },
    { text: '.' },
  ],
  [
    { text: 'Contains data under the ' },
    {
      text: 'Norwegian Licence for Open Government Data (NLOD) 2.0',
      href: 'https://data.norge.no/nlod/en/2.0',
    },
    { text: ' distributed by the ' },
    {
      text: 'Norwegian Coastal Administration',
      href: 'https://www.kystverket.no/sjotransport-og-havn/ais/tilgang-pa-ais-data/',
    },
    { text: '.' },
  ],
  [
    {
      text: 'Data delivered by BarentsWatch',
      href: 'https://www.barentswatch.no/en/articles/api-terms-and-conditions/',
    },
    { text: '. AIS data from the Norwegian Coastal Administration under NLOD 2.0.' },
  ],
  [
    { text: 'Source: ' },
    {
      text: 'Fintraffic / digitraffic.fi',
      href: 'https://www.digitraffic.fi/en/terms-of-service/',
    },
    { text: ', license ' },
    { text: 'CC BY 4.0', href: 'https://creativecommons.org/licenses/by/4.0/' },
    { text: '.' },
  ],
]
