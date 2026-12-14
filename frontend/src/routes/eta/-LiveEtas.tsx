// Live ETAs: what the hub is serving right now, with the model that serves each row.
import React from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { useEtaLive, type EtaLiveRow } from '@/lib/api'
import { etaMethodBadgeClass, etaUrgencyClass, formatEtaHours, isVagueEta, VAGUE_LABEL } from '@/lib/eta'
import { chanceClass, etaMethodLabel, etaTargetLabel, formatChance } from '@/lib/etaPage'
import { formatUtc } from '@/lib/time'
import { ChartSkeleton, EmptyState, useGoToTracker } from '../analytics/-analyticsShared'

const TYPES = [
  ['all', 'All'],
  ['port', 'Ports'],
  ['chokepoint', 'Chokepoints'],
  ['destination', 'Reported destination'],
] as const

const METHODS = [
  ['all', 'Any model'],
  ['ml', 'ML'],
  ['physics', 'Physics'],
  ['naive', 'Distance / speed'],
] as const

const CHANCES = [
  ['0', 'Any chance'],
  ['0.1', '10% or more'],
  ['0.5', '50% or more'],
] as const

const CHANCE_HINT =
  'How likely our AIS is to see the ship arrive there before the ETA expires, stated when the ETA was computed. A dash means an arrival there could not be seen.'

function Pills<T extends string>({
  value,
  onChange,
  options,
  label,
}: {
  value: T
  onChange: (v: T) => void
  options: readonly (readonly [T, string])[]
  label: string
}) {
  return (
    <div className="flex flex-wrap items-center gap-1" role="group" aria-label={label}>
      {options.map(([id, text]) => (
        <button
          key={id}
          type="button"
          onClick={() => onChange(id)}
          aria-pressed={value === id}
          className={`rounded px-2 py-1 text-xs transition-colors ${
            value === id ? 'bg-primary/20 text-primary' : 'text-muted-foreground hover:text-foreground'
          }`}
        >
          {text}
        </button>
      ))}
    </div>
  )
}

function Band({ row }: { row: EtaLiveRow }) {
  if (isVagueEta(row.eta_naive_h) || row.remaining_p10_h == null || row.remaining_p90_h == null) {
    return <span className="text-muted-foreground/60">-</span>
  }
  return (
    <span className="text-muted-foreground">
      {formatEtaHours(row.remaining_p10_h)} to {formatEtaHours(row.remaining_p90_h)}
    </span>
  )
}

export function LiveEtasCard() {
  const [type, setType] = React.useState<(typeof TYPES)[number][0]>('all')
  const [method, setMethod] = React.useState<(typeof METHODS)[number][0]>('all')
  const [chance, setChance] = React.useState<(typeof CHANCES)[number][0]>('0')
  const { data, isLoading } = useEtaLive(type, method, chance, 100)
  const [expanded, setExpanded] = React.useState(false)
  const goToTracker = useGoToTracker()
  const shown = data ? (expanded ? data.rows : data.rows.slice(0, 25)) : []

  return (
    <Card>
      <CardHeader className="gap-3">
        <div>
          <CardTitle className="text-base">Live predictions</CardTitle>
          <p className="mt-1 max-w-3xl text-xs text-muted-foreground">
            The ETAs being served now, soonest first, each with the range that held 80% of recent
            arrivals like it. The estimate is distance over speed, except in the cases where a model
            has beaten that on live calls. More than two days out no time is given, because nothing
            we have is good enough. Remaining time is counted from the clock, not from issue. The
            chance says how likely the ship is to go there at all: read it before the time.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <Pills value={type} onChange={setType} options={TYPES} label="Target type" />
          <Pills value={method} onChange={setMethod} options={METHODS} label="Serving model" />
          <Pills value={chance} onChange={setChance} options={CHANCES} label="Chance of arrival" />
        </div>
      </CardHeader>
      <CardContent>
        {isLoading ? (
          <ChartSkeleton className="h-64" />
        ) : !data || data.rows.length === 0 ? (
          <EmptyState message="No live ETAs match. Predictions refresh with each analytics pass." />
        ) : (
          <>
            <p className="mb-2 text-xs text-muted-foreground tabular-nums">
              {data.total.toLocaleString()} vessel-target pairs
              {Object.entries(data.by_method).map(([m, n]) => (
                <span key={m}>
                  {' · '}
                  {n.toLocaleString()} {etaMethodLabel(m)}
                </span>
              ))}
              {data.total > data.rows.length && ` · the soonest ${data.rows.length} listed`}
              {' · '}computed {formatUtc(data.rows[0]?.issued_at)}
            </p>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[700px] text-xs tabular-nums">
                <thead>
                  <tr className="border-b border-border text-left text-muted-foreground">
                    <th className="py-1.5 pr-3 font-medium">Vessel</th>
                    <th className="py-1.5 pr-3 font-medium">Target</th>
                    <th className="py-1.5 pr-3 text-right font-medium" title={CHANCE_HINT}>
                      Chance
                    </th>
                    <th className="py-1.5 pr-3 text-right font-medium">Arrives in</th>
                    <th className="py-1.5 pr-3 font-medium">80% range</th>
                    <th className="py-1.5 pr-3 font-medium">Arrives</th>
                    <th className="py-1.5 pr-3 font-medium">Lead</th>
                    <th className="py-1.5 font-medium">Estimate</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((r) => (
                    <tr key={`${r.mmsi}-${r.target_id}`} className="border-b border-border/40 hover:bg-muted/30">
                      <td className="py-1.5 pr-3">
                        <button
                          type="button"
                          onClick={() => goToTracker(r.mmsi)}
                          className="max-w-[11rem] truncate text-left font-medium text-foreground/90 hover:text-primary hover:underline"
                          title="Open in the tracker"
                        >
                          {r.name ?? `MMSI ${r.mmsi}`}
                        </button>
                        {r.segment && <span className="ml-1.5 text-[10px] text-muted-foreground/60">{r.segment}</span>}
                      </td>
                      <td className="py-1.5 pr-3">
                        {etaTargetLabel(r.target_id, r.target_name)}
                        {r.target_type === 'destination' && (
                          <span className="ml-1.5 text-[10px] text-muted-foreground/60">reported</span>
                        )}
                        {r.target_observed === false && (
                          <span
                            className="ml-1.5 rounded border border-amber-500/30 bg-amber-500/10 px-1 py-px text-[9px] font-semibold uppercase leading-none text-amber-300"
                            title="Outside our AIS coverage: no arrival has been observed at this target, so this ETA cannot be scored."
                          >
                            not validated
                          </span>
                        )}
                      </td>
                      <td className={`py-1.5 pr-3 text-right ${chanceClass(r.p_arrive)}`}>{formatChance(r.p_arrive)}</td>
                      <td className={`py-1.5 pr-3 text-right font-semibold ${etaUrgencyClass(r.remaining_p50_h)}`}>
                        {isVagueEta(r.eta_naive_h) ? VAGUE_LABEL : formatEtaHours(r.remaining_p50_h)}
                      </td>
                      <td className="py-1.5 pr-3">
                        <Band row={r} />
                      </td>
                      <td className="py-1.5 pr-3 text-muted-foreground">{isVagueEta(r.eta_naive_h) ? '-' : formatUtc(r.eta_arrival_ts)}</td>
                      <td className="py-1.5 pr-3 text-muted-foreground">{r.lead_bucket}</td>
                      <td className="py-1.5">
                        {!isVagueEta(r.eta_naive_h) && <span
                          className={`rounded border px-1 py-px text-[9px] font-semibold uppercase leading-none ${etaMethodBadgeClass(r.method)}`}
                        >
                          {etaMethodLabel(r.method)}
                        </span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {data.rows.length > 25 && (
              <button
                type="button"
                onClick={() => setExpanded((v) => !v)}
                className="mt-2 text-xs text-muted-foreground hover:text-foreground"
              >
                {expanded ? 'Show fewer' : `Show all ${data.rows.length}`}
              </button>
            )}
          </>
        )}
      </CardContent>
    </Card>
  )
}
