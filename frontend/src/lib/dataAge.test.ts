import { describe, expect, it } from 'vitest'
import { dataAge, daysBehind } from './dataAge'

const TODAY = new Date('2026-10-29T23:30:00Z')

describe('daysBehind', () => {
  it('counts calendar days in UTC', () => {
    expect(daysBehind('2026-10-28', TODAY)).toBe(1)
    expect(daysBehind('2026-08-14', TODAY)).toBe(76)
  })
  it('is zero for today regardless of time of day', () => {
    expect(daysBehind('2026-10-29', new Date('2026-10-29T00:00:01Z'))).toBe(0)
    expect(daysBehind('2026-10-29', TODAY)).toBe(0)
  })
  it('accepts a full ISO timestamp by its date part', () => {
    expect(daysBehind('2026-10-27T21:45:00', TODAY)).toBe(2)
  })
  it('crosses the October DST change without an off-by-one', () => {
    expect(daysBehind('2026-10-24', new Date('2026-10-26T12:00:00Z'))).toBe(2)
  })
  it('returns null for missing or malformed dates', () => {
    expect(daysBehind(null, TODAY)).toBeNull()
    expect(daysBehind(undefined, TODAY)).toBeNull()
    expect(daysBehind('', TODAY)).toBeNull()
    expect(daysBehind('last week', TODAY)).toBeNull()
  })
})

describe('dataAge', () => {
  it('is fresh at exactly maxDays and stale one day past it', () => {
    expect(dataAge('2026-10-25', 4, TODAY).stale).toBe(false)
    expect(dataAge('2026-10-24', 4, TODAY).stale).toBe(true)
  })
  it('names the date and the age', () => {
    expect(dataAge('2026-08-14', 4, TODAY).text).toBe('data as of 2026-08-14, 76 days ago')
    expect(dataAge('2026-10-28', 4, TODAY).text).toBe('data as of 2026-10-28, 1 day ago')
    expect(dataAge('2026-10-29', 4, TODAY).text).toBe('data as of 2026-10-29 (today)')
  })
  it('treats an unknown date as stale', () => {
    expect(dataAge(null, 4, TODAY)).toEqual({ text: 'data date unknown', stale: true })
  })
})
