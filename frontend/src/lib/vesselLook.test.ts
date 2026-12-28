import { describe, expect, it } from 'vitest'
import { escapeHtml, hoverHtml, hoverLines, isStopped, markerLook } from './vesselLook'
import type { MapVessel } from '@/lib/api'

const SHIP: MapVessel = {
  mmsi: 1, name: 'A', lat: 0, lon: 0, sog: 12, cog: 90, heading: 95, kind: 'tanker', segment: 'VLCC',
  region: null, updated_ts: '2026-01-01T00:00:00', nav_status: 0, stale: false,
}

describe('isStopped', () => {
  it('follows the reported status or a near-zero speed', () => {
    expect(isStopped({ nav_status: 1, sog: 9 })).toBe(true)
    expect(isStopped({ nav_status: 0, sog: 0.2 })).toBe(true)
    expect(isStopped({ nav_status: 0, sog: 0.3 })).toBe(false)
  })
  it('does not call an unknown speed stopped', () => {
    expect(isStopped({ nav_status: null, sog: null })).toBe(false)
  })
})

describe('markerLook', () => {
  const key = (p: Partial<MapVessel>) => markerLook({ ...SHIP, ...p }).key
  it('changes when the ship turns, stops or goes silent', () => {
    const keys = [key({}), key({ heading: 200 }), key({ sog: 0 }), key({ stale: true })]
    expect(new Set(keys).size).toBe(4)
  })
  it('does not change when only the position or a decimal of the heading moves', () => {
    expect(key({ lat: 5, lon: 6, heading: 95.2 })).toBe(key({}))
  })
  it('uses the course when there is no heading, and ignores both once stopped', () => {
    expect(markerLook({ ...SHIP, heading: null }).course).toBe(90)
    expect(markerLook({ ...SHIP, nav_status: 5 }).course).toBe(0)
  })
  it('keeps a true-north heading of 0 instead of falling back to the course', () => {
    expect(markerLook({ ...SHIP, heading: 0 }).course).toBe(0)
  })
})

describe('hover label', () => {
  it('names an unnamed ship by its MMSI', () => {
    expect(hoverLines({ ...SHIP, name: null })[0]).toBe('MMSI 1')
  })
  it('says a silent ship was not heard instead of giving its old speed', () => {
    expect(hoverLines({ ...SHIP, stale: true })[1]).toBe('VLCC tanker · not heard lately')
  })
  it('escapes markup in a ship name', () => {
    expect(hoverHtml({ ...SHIP, name: '<img src=x>' })).toContain('&lt;img src=x&gt;')
    expect(escapeHtml(`"&'`)).toBe('&quot;&amp;&#39;')
  })
})
