import { describe, expect, it } from 'vitest'
import { feedNoteDue, lostRegions } from './feedChange'

describe('lostRegions', () => {
  it('names only regions that were heard before and are not now', () => {
    expect(
      lostRegions([
        { region: 'suez', has_coverage: false },
        { region: 'gibraltar', has_coverage: true },
        { region: 'arab_gulf', has_coverage: false }, // never heard, so not lost
        { region: 'panama', has_coverage: false },
      ]),
    ).toEqual(['Panama Canal', 'Suez Canal'])
  })
  it('is empty when every region is heard', () => {
    expect(lostRegions([{ region: 'suez', has_coverage: true }])).toEqual([])
  })
})

describe('feedNoteDue', () => {
  it('ends once no 90-day chart reaches back to the old feed', () => {
    expect(feedNoteDue(new Date('2026-12-26T00:00:00Z'))).toBe(true)
    expect(feedNoteDue(new Date('2027-03-23T23:00:00Z'))).toBe(true)
    expect(feedNoteDue(new Date('2027-03-24T00:00:00Z'))).toBe(false)
  })
})
