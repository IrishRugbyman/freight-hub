import { describe, expect, it } from 'vitest'
import { positionAt } from './replay'
import type { ReplayShip } from '@/lib/api'

// Heard from frame 2, moved at 5, silent from 7, back at 10.
const SHIP: ReplayShip = {
  mmsi: 1, name: null, kind: 'bulk', segment: null,
  f: [2, 5, 7, 10], lat: [1, 2, null, 0], lon: [11, 12, null, 0],
}

describe('positionAt', () => {
  it('is null before the ship is first heard', () => {
    expect(positionAt(SHIP, 1)).toBeNull()
  })
  it('holds the last position until the next change', () => {
    expect(positionAt(SHIP, 2)).toEqual([1, 11])
    expect(positionAt(SHIP, 4)).toEqual([1, 11])
    expect(positionAt(SHIP, 5)).toEqual([2, 12])
  })
  it('is null while the ship is silent', () => {
    expect(positionAt(SHIP, 7)).toBeNull()
    expect(positionAt(SHIP, 9)).toBeNull()
  })
  it('accepts 0, 0 as a position', () => {
    expect(positionAt(SHIP, 99)).toEqual([0, 0])
  })
})
