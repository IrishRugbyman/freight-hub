import { describe, expect, it } from 'vitest'
import { buildTrackerSearch, filtersFromSearch, hiddenFromSearch, parseTrackerSearch } from './trackerUrl'

describe('tracker address', () => {
  it('gives back the same page it was built from', () => {
    const s = buildTrackerSearch({
      filters: { kind: 'tanker', region: 'ara', foc: true },
      hidden: new Set(['tanker/VLCC', 'bulk/Panamax']),
      mmsi: 441398000,
      view: { lat: 1.23456, lon: 103.98765, z: 9 },
      pipelineId: null,
    })
    const back = parseTrackerSearch(JSON.parse(JSON.stringify(s)))
    expect(back).toMatchObject({ mmsi: 441398000, lat: 1.235, lon: 103.988, z: 9 })
    expect(filtersFromSearch(back)).toMatchObject({ kind: 'tanker', region: 'ara', foc: true })
    expect(hiddenFromSearch(back)).toEqual(new Set(['bulk/Panamax', 'tanker/VLCC']))
  })
  it('is empty for the page as it first opens', () => {
    const s = buildTrackerSearch({ filters: {}, hidden: new Set(), mmsi: null, view: null, pipelineId: null })
    expect(Object.values(s).every((v) => v === undefined)).toBe(true)
  })
  it('drops malformed values', () => {
    const s = parseTrackerSearch({ mmsi: 'x', lat: 95, lon: 'NaN', z: 99, kind: 3, foc: 'yes', hide: '' })
    expect(Object.values(s).every((v) => v === undefined)).toBe(true)
  })
  it('keeps the equator and the prime meridian', () => {
    expect(parseTrackerSearch({ lat: 0, lon: 0 })).toMatchObject({ lat: 0, lon: 0 })
  })
})
