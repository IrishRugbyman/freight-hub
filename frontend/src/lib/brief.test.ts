import { describe, expect, it } from 'vitest'
import {
  baselineText,
  briefAge,
  formatDelta,
  formatValue,
  formatZ,
  groupItems,
  itemTitle,
  signalSentence,
} from './brief'
import type { BriefItem } from './api'

const item = (over: Partial<BriefItem>): BriefItem => ({
  rank: 1, kind: 'transits', key: 'suez', label: 'suez transits', unit: 'transits', value: 4,
  baseline_median: 20, baseline_sigma: 4.47, n_baseline: 28, delta: -16, z: -3.6, status: 'signal',
  direction: 'down', reason: null, region_coverage: 1, details: {}, ...over,
})

describe('groupItems', () => {
  it('splits by status and keeps rank order inside each group', () => {
    const g = groupItems([
      item({ rank: 1, key: 'a', status: 'signal' }),
      item({ rank: 2, key: 'b', status: 'normal' }),
      item({ rank: 3, key: 'c', status: 'signal' }),
      item({ rank: 4, key: 'd', status: 'no_baseline' }),
      item({ rank: 5, key: 'e', status: 'coverage' }),
    ])
    expect(g.signals.map((i) => i.key)).toEqual(['a', 'c'])
    expect(g.normal.map((i) => i.key)).toEqual(['b'])
    expect(g.unjudged.map((i) => i.key)).toEqual(['d'])
    expect(g.suppressed.map((i) => i.key)).toEqual(['e'])
  })
  it('puts a coverage item with a large z in suppressed, never in signals', () => {
    const g = groupItems([item({ status: 'coverage', z: -9, direction: null })])
    expect(g.signals).toHaveLength(0)
    expect(g.suppressed).toHaveLength(1)
  })
})

describe('itemTitle', () => {
  it('names chokepoints and zones through the region map', () => {
    expect(itemTitle(item({ key: 'hormuz' }))).toBe('Strait of Hormuz transits')
    expect(itemTitle(item({ kind: 'queue', key: 'rotterdam' }))).toBe('Rotterdam anchorage queue')
    expect(itemTitle(item({ kind: 'laden_share', key: 'ara' }))).toBe('ARA (Amsterdam-Rotterdam-Antwerp) laden share')
  })
  it('uses the backend label for events', () => {
    expect(itemTitle(item({ kind: 'events', key: 'gap', label: 'AIS gaps' }))).toBe('AIS gaps')
  })
})

describe('formatValue and formatDelta', () => {
  it('shows a share as a percentage and its delta in percentage points', () => {
    expect(formatValue('laden_share', 0.7142)).toBe('71.4%')
    expect(formatDelta('laden_share', 0.114)).toBe('+11.4 pp')
    expect(formatDelta('laden_share', -0.05)).toBe('-5.0 pp')
  })
  it('shows counts as integers and queues to one decimal', () => {
    expect(formatValue('transits', 1234.4)).toBe('1,234')
    expect(formatValue('queue', 24.96)).toBe('25.0')
    expect(formatDelta('transits', -16)).toBe('-16')
    expect(formatDelta('queue', 4.25)).toBe('+4.3')
  })
  it('never prints a withheld value as a number', () => {
    expect(formatValue('transits', null)).toBe('-')
    expect(formatDelta('transits', undefined)).toBe('-')
    expect(formatZ(null)).toBe('-')
    expect(formatValue('transits', NaN)).toBe('-')
  })
  it('does not sign a zero delta', () => {
    expect(formatDelta('transits', 0)).toBe('0')
  })
})

describe('formatZ', () => {
  it('signs and rounds to one decimal', () => {
    expect(formatZ(-3.58)).toBe('-3.6')
    expect(formatZ(5.04)).toBe('+5.0')
  })
})

describe('baselineText', () => {
  it('states the median and how many days it rests on', () => {
    expect(baselineText(item({}))).toBe('median 20, 28 days')
  })
  it('says so when there is no baseline', () => {
    expect(baselineText(item({ baseline_median: null, n_baseline: 0 }))).toBe('no baseline')
  })
})

describe('briefAge', () => {
  const now = new Date('2026-11-02T08:00:00Z')
  it('is fresh within the hourly cadence', () => {
    expect(briefAge('2026-11-02T07:20:00', now)).toEqual({ text: '40 min ago', stale: false })
  })
  it('reads the zone-less backend timestamp as UTC, not local time', () => {
    expect(briefAge('2026-11-02T04:00:00', now)).toEqual({ text: '4 h ago', stale: true })
  })
  it('is stale when missing or unparsable', () => {
    expect(briefAge(null, now).stale).toBe(true)
    expect(briefAge('garbage', now).stale).toBe(true)
  })
  it('counts days for an old brief', () => {
    expect(briefAge('2026-10-29T08:00:00', now)).toEqual({ text: '4 days ago', stale: true })
  })
})

describe('signalSentence', () => {
  it('states value, usual level, delta and side of baseline', () => {
    expect(signalSentence(item({}))).toBe('4 against a usual 20: -16, below baseline')
    expect(signalSentence(item({ direction: 'up', delta: 6, value: 26 }))).toBe(
      '26 against a usual 20: +6, above baseline',
    )
  })
})
