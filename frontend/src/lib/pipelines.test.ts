import { describe, expect, it } from 'vitest'
import type { PipelineSegment } from './api'
import {
  capacityLabel, countStages, countryName, eventPeriod, eventsByYear, filterPipelines, findPipeline, flowLabel, matchesQuery,
  oilRate, parsePipelineSearch, pipelineLatLngs, placesLabel, yearlyPaceBcm, type StateFilter,
} from './pipelines'

function pipe(over: Partial<PipelineSegment>): PipelineSegment {
  return {
    id: 'x', name: 'X', commodity: 'gas', physical_state: 'flowing', from_country: 'NO', to_country: 'DE',
    transit_countries: [], merged_ids: [], also_listed_as: [], events: [], geometry: 'none', route: null, site: null,
    status_source: 'report',
    operator: null, owner: null, data_source: 'worldmonitor', ...over,
  } as PipelineSegment
}

describe('matchesQuery', () => {
  const ns = pipe({ name: 'Nord Stream 1', operator: 'Nord Stream AG (Gazprom)', from_country: 'RU' })
  it.each(['nord stream', 'nordstream', 'GAZPROM', 'germany', 'russia nord', '  '])('finds Nord Stream with "%s"', (q) => {
    expect(matchesQuery(ns, q)).toBe(true)
  })
  it('needs every word', () => {
    expect(matchesQuery(ns, 'nord norway')).toBe(false)
  })
  it('ignores accents and dashes on both sides', () => {
    const p = pipe({ name: 'Caño Limón–Coveñas' })
    expect(matchesQuery(p, 'cano limon covenas')).toBe(true)
    expect(matchesQuery(p, 'Caño-Limón')).toBe(true)
  })
  it('matches a country from the start of a word only', () => {
    expect(matchesQuery(pipe({ to_country: 'RO' }), 'oman')).toBe(false)
    expect(matchesQuery(pipe({ to_country: 'OM' }), 'oman')).toBe(true)
  })
  it('finds transit countries, other country names and the merged record', () => {
    const p = pipe({ transit_countries: ['TR'], to_country: 'US', also_listed_as: ['Old Name'] })
    for (const q of ['turkey', 'turkiye', 'usa', 'america', 'old name']) {
      expect(matchesQuery(p, q), q).toBe(true)
    }
  })
})

describe('filterPipelines', () => {
  const all = [
    pipe({ id: 'a', physical_state: 'offline' }),
    pipe({ id: 'b', physical_state: 'reduced', commodity: 'oil' }),
    pipe({ id: 'c' }),
    pipe({ id: 'd', physical_state: 'unknown' }),
    pipe({ id: 'e', physical_state: 'construction' }),
    pipe({ id: 'f', physical_state: 'cancelled' }),
    pipe({ id: 'g', physical_state: 'idled', commodity: 'oil' }),
  ]
  const ids = (type: 'all' | 'oil' | 'gas', status: StateFilter) =>
    filterPipelines(all, { q: '', type, status }).map((p) => p.id).join('')
  it('combines commodity and status', () => {
    expect(ids('all', 'all')).toBe('abcdefg')
    expect(ids('all', 'disrupted')).toBe('ab')
    expect(ids('gas', 'disrupted')).toBe('a')
    expect(ids('all', 'flowing')).toBe('c')
    expect(ids('all', 'building')).toBe('e')
    expect(ids('gas', 'closed')).toBe('f')
  })
  it('counts every pipeline in one group', () => {
    expect(countStages(all)).toEqual({ disrupted: 2, flowing: 1, building: 1, planned: 0, closed: 2, unknown: 1 })
  })
})

describe('address', () => {
  it('keeps valid values and drops the rest', () => {
    expect(parsePipelineSearch({ id: 'tap', q: 3, type: 'gas', status: 'broken', view: 'events', other: 1 })).toEqual({
      id: 'tap', q: '3', type: 'gas', status: undefined, view: 'events',
    })
  })
  it('opens a merged record under its kept one', () => {
    const list = [pipe({ id: 'btc', merged_ids: ['btc-az'] })]
    expect(findPipeline(list, 'btc-az')?.id).toBe('btc')
    expect(findPipeline(list, 'gone')).toBeNull()
    expect(findPipeline(list, undefined)).toBeNull()
  })
})

describe('labels', () => {
  it('never rounds a small oil line to zero', () => {
    expect(oilRate(0.024)).toBe('24 kb/d')
    expect(oilRate(1.65)).toBe('1.65 mb/d')
    expect(oilRate(2)).toBe('2 mb/d')
  })
  it('gives the capacity in the unit of the source', () => {
    expect(capacityLabel(pipe({ capacity_bcm_yr: 55 }))).toBe('55 bcm/yr')
    expect(capacityLabel(pipe({ capacity_bcfd: 1.234 }))).toBe('1.23 Bcf/d')
    expect(capacityLabel(pipe({ commodity: 'oil', capacity_mbd: null }))).toBe('')
  })
  it('keeps an unknown country code readable', () => {
    expect(countryName('no')).toBe('Norway')
    expect(countryName('QQ')).toBe('QQ')
    expect(countryName('')).toBe('')
  })
  it('knows the countries of the wider list, in everyday words', () => {
    expect(['KH', 'XK', 'TT', 'GB', 'HK'].map(countryName)).toEqual(['Cambodia', 'Kosovo', 'Trinidad and Tobago', 'UK', 'Hong Kong'])
  })
  it('draws an arrow only where the direction is known', () => {
    const over = { from_country: 'TM', to_country: 'CN', transit_countries: ['UZ', 'KZ'] }
    expect(placesLabel(pipe(over))).toBe('Turkmenistan → China via Uzbekistan, Kazakhstan')
    expect(placesLabel(pipe({ ...over, data_source: 'gem' }))).toBe('Turkmenistan, Uzbekistan, Kazakhstan, China')
    expect(placesLabel(pipe({ from_country: 'CN', to_country: 'CN' }))).toBe('China')
  })
  it('says which way the gas went', () => {
    expect(flowLabel(252.6)).toBe('253 GWh/d')
    expect(flowLabel(-31.8)).toBe('32 GWh/d in reverse')
    expect(flowLabel(6.27)).toBe('6.3 GWh/d')
    expect(flowLabel(0)).toBe('No flow')
  })
  it('turns GWh a day into bcm a year', () => {
    // Nord Stream 1 at its 55 bcm/yr carried about 1,590 GWh/d.
    expect(yearlyPaceBcm(1590)).toBeCloseTo(55, 0)
    expect(yearlyPaceBcm(-1590)).toBeCloseTo(55, 0)
  })
  it('says when an event is still open', () => {
    expect(eventPeriod({ start: '2022-09-26', end: null } as never)).toBe('Since 26 Sept 2022, still open')
    expect(eventPeriod({ start: '2024-01-01', end: '2024-02-03' } as never)).toBe('1 Jan 2024 to 3 Feb 2024')
  })
})

describe('eventsByYear', () => {
  it('groups newest first across pipelines', () => {
    const a = pipe({ id: 'a', events: [{ start: '2022-01-01' }, { start: '2019-05-01' }] as never })
    const b = pipe({ id: 'b', events: [{ start: '2022-09-26' }] as never })
    const got = eventsByYear([a, b, pipe({ id: 'c' })])
    expect(got.map((y) => [y.year, y.items.map((i) => i.pipeline.id).join('')])).toEqual([['2022', 'ba'], ['2019', 'a']])
  })
})

describe('pipelineLatLngs', () => {
  it('draws every line of the route, a site as one point, and nothing without a position', () => {
    expect(pipelineLatLngs(pipe({ geometry: 'route', route: ['_p~iF~ps|U', '_p~iF~ps|U'] }))).toEqual([[[3850, -12020]], [[3850, -12020]]])
    expect(pipelineLatLngs(pipe({ geometry: 'site', site: [30.5, -92] }))).toEqual([[[30.5, -92]]])
    expect(pipelineLatLngs(pipe({ geometry: 'none' }))).toEqual([])
  })
})
