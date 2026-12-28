import { describe, expect, it } from 'vitest'
import { shipBounds } from './bounds'

describe('shipBounds', () => {
  it('is null with no ship', () => {
    expect(shipBounds([])).toBeNull()
  })
  it('gives a single ship a box with some size around it', () => {
    const [[s, w], [n, e]] = shipBounds([{ lat: 1, lon: 100 }])!
    expect(s).toBeLessThan(1)
    expect(n).toBeGreaterThan(1)
    expect(w).toBeLessThan(100)
    expect(e).toBeGreaterThan(100)
  })
  it('keeps both ships when there are only two', () => {
    const [[s], [n]] = shipBounds([{ lat: 1, lon: 0 }, { lat: 9, lon: 0 }])!
    expect(s).toBeLessThan(1)
    expect(n).toBeGreaterThan(9)
  })
  it('ignores one straggler among many ships', () => {
    const cluster = Array.from({ length: 40 }, (_, i) => ({ lat: 1 + i / 100, lon: 103 + i / 100 }))
    const [, [north, east]] = shipBounds([...cluster, { lat: 8, lon: 120 }])!
    expect(north).toBeLessThan(2)
    expect(east).toBeLessThan(104)
  })
})
