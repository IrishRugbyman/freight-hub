import { describe, expect, it } from 'vitest'
import { analyticsCountQualifier, homeCountQualifier, trackerCountLabel } from './counts'

describe('trackerCountLabel', () => {
  it('states both windows when some vessels are dark', () => {
    expect(trackerCountLabel({ shown: 3145, reportingNow: 1443, oceanOnly: true, hideStale: false })).toBe(
      '3,145 ocean-going vessels seen in the last 24 h (1,443 reporting in the last 3 h)',
    )
  })
  it('drops the parenthesis when everything is reporting', () => {
    expect(trackerCountLabel({ shown: 10, reportingNow: 10, oceanOnly: false, hideStale: false })).toBe(
      '10 vessels seen in the last 24 h',
    )
  })
  it('uses the short window alone when dark vessels are hidden', () => {
    expect(trackerCountLabel({ shown: 1443, reportingNow: 1443, oceanOnly: true, hideStale: true })).toBe(
      '1,443 ocean-going vessels reporting in the last 3 h',
    )
  })
  it('is singular for one vessel and follows custom windows', () => {
    expect(
      trackerCountLabel({
        shown: 1, reportingNow: 0, oceanOnly: false, hideStale: false, staleHours: 2, visibleHours: 12,
      }),
    ).toBe('1 vessel seen in the last 12 h (0 reporting in the last 2 h)')
  })
})

describe('qualifiers', () => {
  it('name the window they were given', () => {
    expect(homeCountQualifier(6)).toContain('last 6 h')
    expect(analyticsCountQualifier()).toContain('last 3 h')
    expect(analyticsCountQualifier()).toContain('Small segment excluded')
  })
})
