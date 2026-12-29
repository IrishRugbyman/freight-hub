// Honest wording for a pipeline's status (pure, unit-tested).
//
// `physical_state` is NOT a live flow measurement. It was read in a dated report, or taken from a
// Global Energy Monitor release; some US lines from RexTag have none at all. So the badge says
// "In operation", never "flowing", and the card says who said it and when. Measured flow exists
// for a few European gas lines and is shown apart.
import type { PipelineSegment } from './api'

/** The groups the status filter offers. `flowing` keeps its name: it is in links people saved. */
export type PipelineStage = 'disrupted' | 'flowing' | 'building' | 'planned' | 'closed' | 'unknown'

const STAGE: Record<string, PipelineStage> = {
  offline: 'disrupted', reduced: 'disrupted',
  flowing: 'flowing',
  construction: 'building',
  proposed: 'planned',
  shelved: 'closed', cancelled: 'closed', idled: 'closed', mothballed: 'closed', retired: 'closed',
}

export function pipelineStage(p: Pick<PipelineSegment, 'physical_state'>): PipelineStage {
  return STAGE[p.physical_state] ?? 'unknown'
}

/** Pipes that are in the ground: not planned, being built or given up before they were built. */
export function isBuilt(p: Pick<PipelineSegment, 'physical_state'>): boolean {
  return !['construction', 'proposed', 'shelved', 'cancelled'].includes(p.physical_state)
}

const LABEL: Record<string, string> = {
  flowing: 'In operation', construction: 'Being built', proposed: 'Planned', idled: 'Idle', unknown: 'Status unknown',
}

type Status = Pick<PipelineSegment, 'physical_state' | 'status_source'>

/** Badge text. Offline, reduced and an open event are findings and come first. */
export function pipelineStatusLabel(p: Status, openEvent = false): string {
  const state = p.physical_state
  if (state === 'offline') return 'Offline'
  if (state === 'reduced') return 'Reduced'
  if (openEvent) return 'Event on record'
  if (p.status_source === 'none') return 'No status data'
  return LABEL[state] ?? (state ? state.charAt(0).toUpperCase() + state.slice(1) : LABEL.unknown)
}

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

/** "2026-10" or "2026-10-01" as "October 2026". */
export function monthLabel(iso: string): string {
  return `${MONTHS[Number(iso.slice(5, 7)) - 1] ?? ''} ${iso.slice(0, 4)}`.trim()
}

/** Who gives the status, and as of when. */
export function statusSource(p: Pick<PipelineSegment, 'status_source' | 'status_date'>): string {
  const when = p.status_date ? monthLabel(p.status_date) : 'no date'
  if (p.status_source === 'report') return `Public report, ${when}`
  if (p.status_source === 'gem') return `Global Energy Monitor, ${when} release`
  if (p.status_source === 'import') return `World Monitor list, ${when}`
  return 'No source gives one'
}

/** Hover text spelling out what the badge does and does not claim. */
export function pipelineStatusTooltip(
  p: Status & Pick<PipelineSegment, 'status_date'>, openEvent = false,
): string {
  if (p.status_source === 'none') return 'The US list this pipeline comes from (RexTag) gives no operating status.'
  const event = openEvent ? ' It has an event with no end date: open it to read what happened.' : ''
  return `${pipelineStatusLabel(p)}. ${statusSource(p)}. Not a live flow measurement.${event}`
}

/** One-line note for the top of the pipelines page. */
export function pipelineStatusNote(releases: Record<string, string>): string {
  const parts = Object.entries(releases).map(([what, month]) => `${what} ${monthLabel(month)}`)
  const gem = parts.length ? ` or Global Energy Monitor's latest release (${parts.join(', ')})` : ''
  return `Status is from dated public reports${gem}, not live. Only the flows of some European gas lines are measured (ENTSOG).`
}
