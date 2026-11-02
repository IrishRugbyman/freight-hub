import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { formatAisEta, formatUtc, formatUtcTime, parseUtc } from './time'

const NOW = new Date('2026-11-02T09:00:00Z')

describe('parseUtc', () => {
  it('reads a zone-less timestamp as UTC', () => {
    expect(parseUtc('2026-11-02T00:23:00')?.toISOString()).toBe('2026-11-02T00:23:00.000Z')
  })
  it('accepts a space separator and fractional seconds', () => {
    expect(parseUtc('2026-11-02 00:23:10.5')?.toISOString()).toBe('2026-11-02T00:23:10.500Z')
  })
  it('keeps an explicit Z or offset', () => {
    expect(parseUtc('2026-11-02T00:23:00Z')?.toISOString()).toBe('2026-11-02T00:23:00.000Z')
    expect(parseUtc('2026-11-02T02:23:00+02:00')?.toISOString()).toBe('2026-11-02T00:23:00.000Z')
    expect(parseUtc('2026-11-02T00:23:00.123456+00:00')?.toISOString()).toBe('2026-11-02T00:23:00.123Z')
  })
  it('returns null for empty, null and garbage', () => {
    expect(parseUtc(null)).toBeNull()
    expect(parseUtc('')).toBeNull()
    expect(parseUtc('not a date')).toBeNull()
  })
})

describe('formatUtc', () => {
  it('prints day, month, time and the UTC marker', () => {
    expect(formatUtc('2026-11-02T00:23:00', { now: NOW })).toBe('2 Nov 00:23 UTC')
  })
  it('adds the year only when it differs from the current year', () => {
    expect(formatUtc('2025-12-31T23:59:00', { now: NOW })).toBe('31 Dec 2025 23:59 UTC')
    expect(formatUtc('2027-01-01T00:00:00', { now: NOW })).toBe('1 Jan 2027 00:00 UTC')
  })
  it('honours suffix and withTime options', () => {
    expect(formatUtc('2026-11-02T00:23:00', { now: NOW, suffix: false })).toBe('2 Nov 00:23')
    expect(formatUtc('2026-11-02T00:23:00', { now: NOW, withTime: false })).toBe('2 Nov')
  })
  it('returns a dash for unparsable input', () => {
    expect(formatUtc(undefined)).toBe('-')
    expect(formatUtc('nope')).toBe('-')
  })
})

describe('formatUtc across a DST change in the viewer zone', () => {
  // Europe/Berlin falls back on 2026-10-25 at 01:00 UTC: 00:30 UTC and 01:30 UTC are BOTH
  // 02:30 on a Berlin wall clock. A local-time formatter prints the two instants identically;
  // the UTC formatter must keep them an hour apart.
  const before = process.env.TZ
  beforeAll(() => {
    process.env.TZ = 'Europe/Berlin'
  })
  afterAll(() => {
    if (before === undefined) delete process.env.TZ
    else process.env.TZ = before
  })

  it('premise: the two instants really collide on the local clock', () => {
    const a = new Date('2026-10-25T00:30:00Z')
    const b = new Date('2026-10-25T01:30:00Z')
    expect(a.getHours()).toBe(b.getHours())
  })
  it('keeps the two instants distinct and in UTC', () => {
    const now = new Date('2026-10-25T12:00:00Z')
    expect(formatUtc('2026-10-25T00:30:00Z', { now })).toBe('25 Oct 00:30 UTC')
    expect(formatUtc('2026-10-25T01:30:00Z', { now })).toBe('25 Oct 01:30 UTC')
  })
  it('does not shift a zone-less backend timestamp by the local offset', () => {
    const now = new Date('2026-07-01T12:00:00Z')
    // Summer (UTC+2) and winter (UTC+1) must print the same wall time they were given.
    expect(formatUtc('2026-07-01T10:00:00', { now })).toBe('1 Jul 10:00 UTC')
    expect(formatUtc('2026-12-01T10:00:00', { now })).toBe('1 Dec 10:00 UTC')
  })
})

describe('formatUtcTime', () => {
  it('prints time of day with the marker', () => {
    expect(formatUtcTime('2026-11-02T07:05:00')).toBe('07:05 UTC')
    expect(formatUtcTime('2026-11-02T07:05:00', { suffix: false })).toBe('07:05')
    expect(formatUtcTime(null)).toBe('-')
  })
})

describe('formatAisEta', () => {
  it('formats the MM-DD HH:MM AIS shape', () => {
    expect(formatAisEta('11-02 00:23', NOW)).toBe('2 Nov 00:23 UTC')
  })
  it('rolls into next year when that is nearer to now', () => {
    expect(formatAisEta('01-05 06:00', new Date('2026-12-28T00:00:00Z'))).toBe('5 Jan 2027 06:00 UTC')
  })
  it('stays in the current year for a past date within months', () => {
    expect(formatAisEta('08-26 12:00', NOW)).toBe('26 Aug 12:00 UTC')
  })
  it('handles 29 Feb only in a leap year and never invents a day', () => {
    expect(formatAisEta('02-29 10:00', new Date('2028-02-01T00:00:00Z'))).toBe('29 Feb 10:00 UTC')
    // 2026 and 2027 are not leap years: the only valid candidate is 2028, shown with its year.
    expect(formatAisEta('02-29 10:00', new Date('2027-03-01T00:00:00Z'))).toMatch(/^29 Feb 2028 /)
  })
  it('passes through anything that is not the AIS shape', () => {
    expect(formatAisEta('ASAP', NOW)).toBe('ASAP')
    expect(formatAisEta('13-40 99:99', NOW)).toBe('13-40 99:99')
    expect(formatAisEta(null, NOW)).toBe('-')
  })
})
