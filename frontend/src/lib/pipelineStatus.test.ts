import { describe, expect, it } from 'vitest'
import { pipelineStatusLabel, pipelineStatusTooltip } from './pipelineStatus'

describe('pipelineStatusLabel', () => {
  it('keeps offline and reduced as findings', () => {
    expect(pipelineStatusLabel('offline', 'worldmonitor')).toBe('Offline')
    expect(pipelineStatusLabel('reduced', 'worldmonitor')).toBe('Reduced')
  })
  it('never prints a bare "flowing": it is labelled as a listing', () => {
    expect(pipelineStatusLabel('flowing', 'worldmonitor')).toBe('Listed as flowing')
  })
  it('says RexTag pipelines have no status data, whatever the default state is', () => {
    expect(pipelineStatusLabel('flowing', 'rextag')).toBe('No status data')
  })
  it('says an event is on record instead of a bare "flowing" or "unknown"', () => {
    expect(pipelineStatusLabel('flowing', 'worldmonitor', true)).toBe('Event on record')
    expect(pipelineStatusLabel('unknown', 'worldmonitor', true)).toBe('Event on record')
    expect(pipelineStatusLabel('reduced', 'worldmonitor', true)).toBe('Reduced')
    expect(pipelineStatusTooltip('flowing', 'worldmonitor', true)).not.toMatch(/no open event/)
  })
  it('handles unknown and unexpected states', () => {
    expect(pipelineStatusLabel('unknown', 'worldmonitor')).toBe('Status unknown')
    expect(pipelineStatusLabel('', 'worldmonitor')).toBe('Status unknown')
    expect(pipelineStatusLabel('mothballed', 'worldmonitor')).toBe('Mothballed')
  })
})

describe('pipelineStatusTooltip', () => {
  it('disclaims live flow for every flowing row', () => {
    expect(pipelineStatusTooltip('flowing', 'worldmonitor')).toMatch(/not a live flow measurement/)
    expect(pipelineStatusTooltip('flowing', 'rextag')).toMatch(/no operating status/)
  })
  it('names the source for a disruption', () => {
    expect(pipelineStatusTooltip('offline', 'worldmonitor')).toMatch(/World Monitor/)
  })
})
