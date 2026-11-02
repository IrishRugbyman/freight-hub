import { describe, expect, it } from 'vitest'
import { REGION_NAMES, regionLabel, regionShort } from './regions'

describe('regionLabel', () => {
  it('expands ARA to its full name', () => {
    expect(regionLabel('ara')).toBe('ARA (Amsterdam-Rotterdam-Antwerp)')
  })
  it('names multi-word ids', () => {
    expect(regionLabel('us_gulf')).toBe('US Gulf')
    expect(regionLabel('laconian_gulf')).toBe('Laconian Gulf (Greece)')
  })
  it('title-cases an unknown id instead of showing it raw', () => {
    expect(regionLabel('some_new_zone')).toBe('Some New Zone')
  })
  it('returns empty string for null, undefined and empty', () => {
    expect(regionLabel(null)).toBe('')
    expect(regionLabel(undefined)).toBe('')
    expect(regionLabel('')).toBe('')
  })
})

describe('regionShort', () => {
  it('is compact for known ids and falls back for unknown', () => {
    expect(regionShort('ara')).toBe('ARA')
    expect(regionShort('mystery_box')).toBe('Mystery Box')
  })
})

describe('REGION_NAMES', () => {
  it('has no raw snake_case in any display name', () => {
    for (const [id, n] of Object.entries(REGION_NAMES)) {
      expect(n.label, id).not.toContain('_')
      expect(n.short, id).not.toContain('_')
    }
  })
})
