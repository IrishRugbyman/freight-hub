import { describe, expect, it } from 'vitest'
import {
  hasFilters, heardLabel, hiddenFilterCount, listParams, nextSort, parseFleetSearch, typeLabel,
} from './fleet'

describe('parseFleetSearch', () => {
  it('keeps a plain visit plain, the old live_only=false link included', () => {
    const s = parseFleetSearch({ live_only: false, types: 'tanker,bulk' })
    expect(Object.values(s).every((v) => v === undefined)).toBe(true)
  })

  it('reads a number typed as the search text', () => {
    expect(parseFleetSearch({ q: 9904766 }).q).toBe('9904766')
  })

  it('drops malformed values', () => {
    const s = parseFleetSearch({ ship: 'x', page: -2, risk_min: '50', order: 'up', q: '  ', dwt_min: 1.5 })
    expect(Object.values(s).every((v) => v === undefined)).toBe(true)
  })
})

describe('listParams', () => {
  it('leaves the open card out of the request and fills in the default types', () => {
    expect(listParams({ ship: 9904766, flag: 'Malta' })).toEqual({ flag: 'Malta', types: 'tanker,bulk' })
    expect(listParams({ types: 'all' }).types).toBe('all')
  })
})

describe('filter counts', () => {
  it('counts only what the closed panel hides', () => {
    const s = { q: 'abc', flag: 'Malta', built_min: 2010, pi_club: 'UK P&I Club' }
    expect(hiddenFilterCount(s, false)).toBe(2)
    expect(hiddenFilterCount(s, true)).toBe(3)
  })

  it('does not take sorting, page or an open card for a filter', () => {
    expect(hasFilters({ sort: 'dwt', order: 'desc', page: 3, ship: 1 })).toBe(false)
    expect(hasFilters({ detention_min: 0 })).toBe(true)
  })
})

describe('nextSort', () => {
  it('shows the largest or riskiest ships first, names from A', () => {
    expect(nextSort({}, 'dwt')).toEqual({ sort: 'dwt', order: 'desc' })
    expect(nextSort({}, 'flag')).toEqual({ sort: 'flag', order: 'asc' })
  })

  it('turns round on the second click, the default column included', () => {
    expect(nextSort({ sort: 'dwt', order: 'desc' }, 'dwt').order).toBe('asc')
    expect(nextSort({}, 'ship_name').order).toBe('desc')
  })
})

describe('heardLabel', () => {
  const now = new Date('2026-12-29T12:00:00Z')
  const at = (last_heard: string | null, live = false) => heardLabel({ live, last_heard }, now)

  it('goes from hours to days to months', () => {
    expect(at('2026-12-29T11:00:00', true)).toBe('Live')
    expect(at('2026-12-29T07:00:00')).toBe('5 h ago')
    expect(at('2026-12-28T11:00:00')).toBe('1 d ago')
    expect(at('2026-12-01T12:00:00')).toBe('28 d ago')
    expect(at('2026-08-01T12:00:00')).toBe('5 months ago')
  })

  it('says so when AIS never heard the ship', () => {
    expect(at(null)).toBe('Never heard')
  })
})

describe('typeLabel', () => {
  it('marks a type that comes from AIS only', () => {
    expect(typeLabel({ ship_type: 'Bulk Carrier', kind: 'bulk' })).toBe('Bulk Carrier')
    expect(typeLabel({ ship_type: null, kind: 'tanker' })).toBe('Tanker (AIS)')
    expect(typeLabel({ ship_type: null, kind: null })).toBeNull()
  })
})
