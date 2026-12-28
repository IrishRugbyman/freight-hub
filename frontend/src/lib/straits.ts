/** Straits charted from IMF PortWatch (backend `app/portwatch.py` holds the same keys). */

/** In the order offered on /cycle: the two that carry a signal first. */
export const PORTWATCH_STRAITS = [
  'hormuz', 'suez', 'bab_el_mandeb', 'cape_good_hope', 'panama', 'bosphorus_dardanelles',
  'gibraltar', 'dover_channel', 'singapore_malacca', 'taiwan_strait',
]

export const STRAIT_TYPES = [
  { key: 'tanker', label: 'Tankers', color: '#f97316' },
  { key: 'dry_bulk', label: 'Dry bulk', color: '#38bdf8' },
  { key: 'container', label: 'Container ships', color: '#a78bfa' },
]
