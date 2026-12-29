import { describe, expect, it } from 'vitest'
import {
  isBuilt, pipelineStage, pipelineStatusLabel, pipelineStatusNote, pipelineStatusTooltip, statusSource,
} from './pipelineStatus'

const st = (physical_state: string, status_source = 'gem', status_date: string | null = '2026-10-01') =>
  ({ physical_state, status_source, status_date })

describe('pipelineStatusLabel', () => {
  it('keeps offline and reduced as findings, also with an open event', () => {
    expect(pipelineStatusLabel(st('offline', 'report'))).toBe('Offline')
    expect(pipelineStatusLabel(st('reduced', 'report'), true)).toBe('Reduced')
  })
  it('never prints "flowing": operating is not measured flow', () => {
    expect(pipelineStatusLabel(st('flowing'))).toBe('In operation')
  })
  it('says when no source gives a status, whatever the default state is', () => {
    expect(pipelineStatusLabel(st('flowing', 'none'))).toBe('No status data')
  })
  it('says an event is on record instead of a calm status', () => {
    expect(pipelineStatusLabel(st('flowing', 'report'), true)).toBe('Event on record')
    expect(pipelineStatusLabel(st('unknown', 'report'), true)).toBe('Event on record')
  })
  it.each([
    ['construction', 'Being built'], ['proposed', 'Planned'], ['cancelled', 'Cancelled'], ['idled', 'Idle'],
    ['mothballed', 'Mothballed'], ['unknown', 'Status unknown'], ['', 'Status unknown'],
  ])('words "%s" as "%s"', (state, label) => {
    expect(pipelineStatusLabel(st(state))).toBe(label)
  })
})

describe('where the status comes from', () => {
  it('names the source and its month', () => {
    expect(statusSource(st('flowing', 'report', '2026-06-24'))).toBe('Public report, June 2026')
    expect(statusSource(st('flowing'))).toBe('Global Energy Monitor, October 2026 release')
    expect(statusSource(st('flowing', 'import', null))).toBe('World Monitor list, no date')
  })
  it('disclaims live flow on hover', () => {
    expect(pipelineStatusTooltip(st('flowing'))).toMatch(/In operation.*October 2026.*Not a live flow/)
    expect(pipelineStatusTooltip(st('flowing', 'none', null))).toMatch(/no operating status/)
  })
  it('leaves Global Energy Monitor out of the note when its data did not load', () => {
    expect(pipelineStatusNote({ gas: '2026-10', oil: '2026-06' })).toContain('(gas October 2026, oil June 2026)')
    expect(pipelineStatusNote({})).not.toContain('Global Energy Monitor')
  })
})

describe('pipelineStage', () => {
  it.each([
    ['offline', 'disrupted', true], ['reduced', 'disrupted', true], ['flowing', 'flowing', true],
    ['construction', 'building', false], ['proposed', 'planned', false], ['cancelled', 'closed', false],
    ['shelved', 'closed', false], ['retired', 'closed', true], ['unknown', 'unknown', true],
  ])('%s is %s', (state, stage, built) => {
    expect(pipelineStage(st(state))).toBe(stage)
    expect(isBuilt(st(state))).toBe(built)
  })
})
