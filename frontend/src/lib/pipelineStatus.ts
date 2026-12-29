// Honest wording for a pipeline's status (pure, unit-tested).
//
// `physical_state` is NOT a live flow measurement. It is a field of the World Monitor open
// dataset (a classifier over public reports, refreshed only when its fetcher runs). The US gas
// pipelines from RexTag have no status at all: the API labels every one "flowing" as a default.
// Showing a bare "FLOWING" next to 660 rows read as live telemetry, so the UI says where the
// word comes from. Measured flow exists for a few European gas lines and is shown apart.

export type PipelineDataSource = 'worldmonitor' | 'rextag' | string

/** Badge text for a state. Offline, reduced and an open event are findings; the rest a default. */
export function pipelineStatusLabel(state: string, source: PipelineDataSource, openEvent = false): string {
  if (state === 'offline') return 'Offline'
  if (state === 'reduced') return 'Reduced'
  if (source === 'rextag') return 'No status data'
  if (openEvent) return 'Event on record'
  if (state === 'flowing') return 'Listed as flowing'
  if (state === 'unknown') return 'Status unknown'
  return state ? state.charAt(0).toUpperCase() + state.slice(1) : 'Status unknown'
}

/** Hover text spelling out what the badge does and does not claim. */
export function pipelineStatusTooltip(state: string, source: PipelineDataSource, openEvent = false): string {
  if (source === 'rextag') {
    return 'US domestic gas pipeline from RexTag: the source carries no operating status, so none is claimed. Shown as flowing only because that is the default.'
  }
  if (state === 'offline' || state === 'reduced') {
    return `Status as recorded in the World Monitor dataset (classified from public reports, not live flow data): ${state}.`
  }
  const listed = state === 'flowing' ? 'listed as flowing' : 'of unknown status'
  if (openEvent) {
    return `In the World Monitor dataset this pipeline is ${listed}, with an event that has no end date: open it to read what happened.`
  }
  return `In the World Monitor dataset this pipeline is ${listed}, with no open event. This is not a live flow measurement.`
}

/** One-line note for the top of the pipelines page. */
export const PIPELINE_STATUS_NOTE =
  'Status is as recorded in the World Monitor dataset, from public reports. "Listed as flowing" means no open event on record; US pipelines from RexTag have no status data. Measured flows, for some European gas lines, are from ENTSOG.'
