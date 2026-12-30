// Live ETAs: what the hub is serving right now, with the model that serves each row.
import React from 'react'
import { getRouteApi } from '@tanstack/react-router'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { useEtaLive, type EtaLiveRow } from '@/lib/api'
import { etaMethodBadgeClass, etaUrgencyClass, formatEtaHours, isVagueEta, VAGUE_LABEL } from '@/lib/eta'
import {
  chanceClass, etaMethodLabel, etaTargetLabel, formatChance, LIKELY, minChance, type EtaSearch,
} from '@/lib/etaPage'
import { formatUtc } from '@/lib/time'
import { ChartSkeleton, useGoToTracker } from '../analytics/-analyticsShared'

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
  ['likely', '50% or more'],
  ['0.1', '10% or more'],
  ['any', 'Any chance'],
] as const

/** Every row the API can send, so "Show all" shows all of them. */
const MAX_ROWS = 1000
const FIRST_ROWS = 25

const route = getRouteApi('/eta')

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

function Target({ row }: { row: EtaLiveRow }) {
  return (
    <>
      {etaTargetLabel(row.target_id, row.target_name)}
      {row.target_type === 'destination' && (
        <span className="ml-1.5 text-[10px] text-muted-foreground/60">reported</span>
      )}
      {row.target_observed === false && (
        <span
          className="ml-1.5 rounded border border-amber-500/30 bg-amber-500/10 px-1 py-px text-[9px] font-semibold uppercase leading-none text-amber-300"
          title="Outside our AIS coverage: no arrival has been observed at this target, so this ETA cannot be scored."
        >
          not validated
        </span>
      )}
    </>
  )
}

function LiveRow({ row: r, onOpen }: { row: EtaLiveRow; onOpen: (mmsi: number) => void }) {
  const vague = isVagueEta(r.eta_naive_h)
  // A near time stands out only when the ship is likely to go there.
  const urgency = !vague && (r.p_arrive ?? 0) >= LIKELY ? etaUrgencyClass(r.remaining_p50_h) : 'text-foreground/80'
  const wide = 'hidden py-1.5 pr-3 sm:table-cell'
  return (
    <tr className="border-b border-border/40 hover:bg-muted/30">
      <td className="py-1.5 pr-3">
        <button
          type="button"
          onClick={() => onOpen(r.mmsi)}
          className="max-w-[11rem] truncate text-left font-medium text-foreground/90 hover:text-primary hover:underline"
          title="Open in the tracker"
        >
          {r.name ?? `MMSI ${r.mmsi}`}
        </button>
        {r.segment && <span className="ml-1.5 text-[10px] text-muted-foreground/60">{r.segment}</span>}
        <div className="text-muted-foreground sm:hidden">
          to <Target row={r} />
        </div>
      </td>
      <td className={wide}>
        <Target row={r} />
      </td>
      <td className={`py-1.5 pr-3 text-right ${chanceClass(r.p_arrive)}`}>{formatChance(r.p_arrive)}</td>
      <td className={`py-1.5 text-right font-semibold sm:pr-3 ${urgency}`}>
        {vague ? VAGUE_LABEL : formatEtaHours(r.remaining_p50_h)}
        {!vague && (
          <div className="whitespace-nowrap text-[10px] font-normal text-muted-foreground sm:hidden">{formatUtc(r.eta_arrival_ts)}</div>
        )}
      </td>
      <td className={wide}>
        <Band row={r} />
      </td>
      <td className={`${wide} text-muted-foreground`}>{vague ? '-' : formatUtc(r.eta_arrival_ts)}</td>
      <td className={`${wide} text-muted-foreground`}>{r.lead_bucket}</td>
      <td className="hidden py-1.5 sm:table-cell">
        {!vague && (
          <span
            className={`rounded border px-1 py-px text-[9px] font-semibold uppercase leading-none ${etaMethodBadgeClass(r.method)}`}
          >
            {etaMethodLabel(r.method)}
          </span>
        )}
      </td>
    </tr>
  )
}

export function LiveEtasCard() {
  const search = route.useSearch()
  const navigate = route.useNavigate()
  const set = (patch: EtaSearch) => void navigate({ search: (s) => ({ ...s, ...patch }), replace: true })
  const { data, isLoading, isError, refetch } = useEtaLive(
    search.to ?? 'all', search.model ?? 'all', minChance(search.chance), MAX_ROWS,
  )
  const [expanded, setExpanded] = React.useState(false)
  const goToTracker = useGoToTracker()
  const shown = data ? (expanded ? data.rows : data.rows.slice(0, FIRST_ROWS)) : []
  const wide = 'hidden py-1.5 pr-3 font-medium sm:table-cell'
  const link = 'text-primary hover:underline'

  return (
    <Card>
      <CardHeader className="gap-3">
        <div>
          <CardTitle className="text-base">Live predictions</CardTitle>
          <p className="mt-1 max-w-3xl text-xs text-muted-foreground">
            Recomputed every hour, soonest first, each with a range meant to hold 80% of arrivals. Port
            times come from a model refitted every night, strait times from distance over speed. The list
            opens on ships with at least an even chance of going there; the others are one click away. More
            than two days out no time is given, because nothing we have is good enough.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <Pills
            value={search.to ?? 'all'}
            onChange={(v) => set({ to: v === 'all' ? undefined : v })}
            options={TYPES}
            label="Target type"
          />
          <Pills
            value={search.model ?? 'all'}
            onChange={(v) => set({ model: v === 'all' ? undefined : v })}
            options={METHODS}
            label="Serving model"
          />
          <Pills
            value={search.chance ?? 'likely'}
            onChange={(v) => set({ chance: v === 'likely' ? undefined : v })}
            options={CHANCES}
            label="Chance of arrival"
          />
        </div>
      </CardHeader>
      <CardContent>
        {isLoading ? (
          <ChartSkeleton className="h-64" />
        ) : isError || !data ? (
          <p className="py-6 text-center text-sm text-muted-foreground">
            The live ETAs could not be loaded.{' '}
            <button type="button" onClick={() => void refetch()} className={link}>Try again</button>
          </p>
        ) : data.rows.length === 0 ? (
          <p className="py-6 text-center text-sm text-muted-foreground">
            No live ETA matches these filters.{' '}
            {search.chance !== 'any' && (
              <button type="button" onClick={() => set({ chance: 'any' })} className={link}>
                Include unlikely arrivals
              </button>
            )}
          </p>
        ) : (
          <>
            <p className="mb-2 text-xs text-muted-foreground tabular-nums">
              {data.total.toLocaleString('en-US')} vessel-target {data.total === 1 ? 'pair' : 'pairs'}
              {Object.entries(data.by_method).map(([m, n]) => (
                <span key={m}>
                  {' · '}
                  {n.toLocaleString('en-US')} {etaMethodLabel(m)}
                </span>
              ))}
              {(data.n_out_of_reach ?? 0) > 0 &&
                ` · ${data.n_out_of_reach} left out, now too far away to arrive in time`}
              {' · '}computed {formatUtc(data.rows[0]?.issued_at)}
            </p>
            <div className="overflow-x-auto">
              <table className="w-full text-xs tabular-nums sm:min-w-[700px]">
                <thead>
                  <tr className="border-b border-border text-left text-muted-foreground">
                    <th className="py-1.5 pr-3 font-medium">Vessel</th>
                    <th className={wide}>Target</th>
                    <th className="py-1.5 pr-3 text-right font-medium" title={CHANCE_HINT}>
                      Chance
                    </th>
                    <th className="py-1.5 text-right font-medium sm:pr-3">Arrives in</th>
                    <th className={wide}>80% range</th>
                    <th className={wide}>Arrives</th>
                    <th className={wide}>Lead</th>
                    <th className="hidden py-1.5 font-medium sm:table-cell">Estimate</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((r) => (
                    <LiveRow key={`${r.mmsi}-${r.target_id}`} row={r} onOpen={goToTracker} />
                  ))}
                </tbody>
              </table>
            </div>
            {data.rows.length > FIRST_ROWS && (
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
