// Honest wording for a pipeline's status (pure, unit-tested).
//
// `physical_state` is NOT a live flow measurement. It is a field of the World Monitor open
// dataset (a classifier over public reports, ingested into market_data.pipeline_registry and
// refreshed only when that fetcher runs; the newest evidence in it was dated April 2026).
// The 104 RexTag US gas pipelines have no status at all: the API labels every one "flowing" as
// a default. Showing a bare "FLOWING" next to 660 rows read as live telemetry, so the UI says
// where the word comes from.

export type PipelineDataSource = 'worldmonitor' | 'rextag' | string

/** Badge text for a state. Only offline and reduced are positive findings; the rest is a default. */
export function pipelineStatusLabel(state: string, source: PipelineDataSource): string {
  if (state === 'offline') return 'Offline'
  if (state === 'reduced') return 'Reduced'
  if (source === 'rextag') return 'No status data'
  if (state === 'flowing') return 'Listed as flowing'
  if (state === 'unknown') return 'Status unknown'
  return state ? state.charAt(0).toUpperCase() + state.slice(1) : 'Status unknown'
}

/** Hover text spelling out what the badge does and does not claim. */
export function pipelineStatusTooltip(state: string, source: PipelineDataSource): string {
  if (source === 'rextag') {
    return 'US domestic gas pipeline from RexTag: the source carries no operating status, so none is claimed. Shown as flowing only because that is the default.'
  }
  if (state === 'offline' || state === 'reduced') {
    return `Status as recorded in the World Monitor dataset (classified from public reports, not live flow data): ${state}.`
  }
  return 'Status as recorded in the World Monitor dataset: no disruption on record. This is not a live flow measurement.'
}

/** One-line note for the top of the pipelines page. */
export const PIPELINE_STATUS_NOTE =
  'Status is as recorded in the World Monitor dataset (classified from public reports, no live flow data). "Listed as flowing" means no disruption on record; US pipelines from RexTag have no status data.'
