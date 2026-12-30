// Out-of-time validation: the weekly-retrain pipeline trained before a cutoff, scored once after it.
import React from 'react'
import {
  Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { useEtaOot, type EtaOotResponse } from '@/lib/api'
import {
  differenceVerdict, formatMedianCi, formatSigned, inSampleMedian, OOT_MODEL_META, OOT_MODEL_ORDER,
  ootComparison, ootRow,
} from '@/lib/etaPage'
import { formatUtc } from '@/lib/time'
import {
  ChartSkeleton, EmptyState, LEGEND_STYLE, TOOLTIP_STYLE,
} from '../analytics/-analyticsShared'

const LEADS = ['0-6h', '6-12h', '12-24h', '24-48h', '48h+'] as const
const TYPES = [
  ['all', 'All targets'],
  ['port', 'Ports'],
  ['chokepoint', 'Chokepoints'],
] as const
const CHART_MODELS = ['naive', 'physics_v1', 'served'] as const

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="rounded-md border border-border bg-muted/20 px-3 py-2">
      <div className="text-[10px] uppercase tracking-wide text-muted-foreground">{label}</div>
      <div className="mt-0.5 text-sm tabular-nums">{children}</div>
    </div>
  )
}

const day = (ts: string | null | undefined) => formatUtc(ts, { withTime: false })

function Setup({ oot }: { oot: EtaOotResponse }) {
  const { train, test, outage } = oot
  if (!train || !test || !outage) return null
  return (
    <div className="space-y-3">
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
        <Fact label="Cutoff">{day(oot.cutoff)}</Fact>
        <Fact label="Trained on">
          {day(train.first_arrival)} to {day(train.last_arrival)}
          <div className="text-[11px] text-muted-foreground">
            {train.n_voyages.toLocaleString()} voyages, {train.n_samples.toLocaleString()} samples
          </div>
        </Fact>
        <Fact label="Scored once on">
          {day(test.first_arrival)} to {day(test.last_arrival)}
          <div className="text-[11px] text-muted-foreground">
            {test.n_voyages.toLocaleString()} voyages, {test.n_scored.toLocaleString()} samples
          </div>
        </Fact>
        <Fact label="Run">{oot.run_date ?? '-'}</Fact>
      </div>
      <p className="rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200/90">
        <span className="font-semibold">AIS outage excluded.</span> The collector recorded nothing
        from {formatUtc(outage.start)} to {formatUtc(outage.end)}. Every sample whose track window
        ({outage.lookback_h} h of trailing speed before the fix to {outage.lookahead_h} h after the
        arrival, while the arrival episode closes) touches that gap was dropped:{' '}
        <span className="tabular-nums font-medium">
          {outage.excluded_samples.toLocaleString()} samples from {outage.excluded_voyages.toLocaleString()} voyages
        </span>{' '}
        ({outage.excluded_before_outage.toLocaleString()} just before it,{' '}
        {outage.excluded_after_outage.toLocaleString()} just after) out of{' '}
        {outage.samples_before_exclusion.toLocaleString()}. The test period starts after the gap
        has closed.
      </p>
    </div>
  )
}

function VerdictChip({ verdict }: { verdict: ReturnType<typeof differenceVerdict> }) {
  if (!verdict) return null
  const cls =
    verdict === 'better'
      ? 'text-emerald-400'
      : verdict === 'worse'
        ? 'text-red-400'
        : 'text-muted-foreground'
  const text = verdict === 'better' ? 'better' : verdict === 'worse' ? 'worse' : 'no clear difference'
  return <span className={`text-[10px] ${cls}`}>{text}</span>
}

type Basis = 'actual' | 'predicted'

function Table({ oot, type, basis }: { oot: EtaOotResponse; type: string; basis: Basis }) {
  const rows = ['all', ...LEADS] as const
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[820px] text-xs tabular-nums">
        <thead>
          <tr className="border-b border-border text-left text-muted-foreground">
            <th className="py-1.5 pr-3 font-medium">{basis === 'actual' ? 'True lead' : 'Served lead'}</th>
            <th className="py-1.5 pr-3 text-right font-medium">Voyages{basis === 'predicted' ? ' (served)' : ''}</th>
            {OOT_MODEL_ORDER.map((m) => (
              <th key={m} className="py-1.5 pr-3 font-medium" title={OOT_MODEL_META[m].hint}>
                <span className="inline-flex items-center gap-1.5">
                  <span className="inline-block h-2 w-2 rounded-sm" style={{ backgroundColor: OOT_MODEL_META[m].hex }} />
                  {OOT_MODEL_META[m].label}
                </span>
              </th>
            ))}
            <th className="py-1.5 font-medium">Served vs naive</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((lead) => {
            const ref = ootRow(oot, 'served', lead, type, basis)
            const cmp = basis === 'actual' ? ootComparison(oot, 'served', 'naive', lead, type) : undefined
            const naiveRow = ootRow(oot, 'naive', lead, type, basis)
            const delta =
              basis === 'actual'
                ? cmp?.delta_med_abs_err_h
                : ref?.med_abs_err_h != null && naiveRow?.med_abs_err_h != null
                  ? ref.med_abs_err_h - naiveRow.med_abs_err_h
                  : null
            return (
              <tr key={lead} className={`border-b border-border/40 ${lead === 'all' ? 'bg-muted/20 font-medium' : ''}`}>
                <td className="py-1.5 pr-3">{lead === 'all' ? 'All leads' : lead}</td>
                <td className="py-1.5 pr-3 text-right text-muted-foreground">
                  {ref ? ref.n_voyages.toLocaleString() : '-'}
                </td>
                {OOT_MODEL_ORDER.map((m) => {
                  const r = ootRow(oot, m, lead, type, basis)
                  return (
                    <td key={m} className="py-1.5 pr-3">
                      {r && !r.published ? (
                        <span className="text-muted-foreground/60" title="Below the publish floor">
                          too few
                        </span>
                      ) : (
                        formatMedianCi(r)
                      )}
                    </td>
                  )
                })}
                <td className="py-1.5">
                  {delta != null ? (
                    <>
                      {formatSigned(delta)} <VerdictChip verdict={differenceVerdict(cmp)} />
                    </>
                  ) : (
                    '-'
                  )}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function Chart({ oot, type, basis }: { oot: EtaOotResponse; type: string; basis: Basis }) {
  const data = LEADS.map((lead) => {
    const row: Record<string, number | string> = { bucket: lead }
    for (const m of CHART_MODELS) {
      const r = ootRow(oot, m, lead, type, basis)
      if (r?.published && r.med_abs_err_h != null) row[m] = Number(r.med_abs_err_h.toFixed(2))
    }
    return row
  })
  return (
    <div className="h-64">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 8, left: -8, bottom: 4 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" vertical={false} />
          <XAxis dataKey="bucket" tick={{ fontSize: 11 }} stroke="var(--color-muted-foreground)" />
          <YAxis
            tick={{ fontSize: 11 }}
            stroke="var(--color-muted-foreground)"
            label={{ value: 'median |err| (h)', angle: -90, position: 'insideLeft', style: { fontSize: 10, fill: 'var(--color-muted-foreground)' } }}
          />
          <Tooltip contentStyle={TOOLTIP_STYLE} formatter={(v, n) => [`${v}h`, OOT_MODEL_META[String(n)]?.label ?? String(n)]} />
          <Legend wrapperStyle={LEGEND_STYLE} formatter={(n) => OOT_MODEL_META[String(n)]?.label ?? String(n)} />
          {CHART_MODELS.map((m) => (
            <Bar key={m} dataKey={m} fill={OOT_MODEL_META[m].hex} radius={[2, 2, 0, 0]} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

/**
 * The headline, stated under both ways of bucketing, and the side-by-side with the in-sample
 * scoreboard. By true lead (the scoreboard's framing) the model looks far ahead of naive; by
 * the lead the model itself reports (what a user sees) the gap at 24-48 h is gone. Both are
 * true, so both are shown.
 */
function VersusInSample({ oot }: { oot: EtaOotResponse }) {
  const lead = '24-48h'
  const actual = { s: ootRow(oot, 'served', lead, 'all'), n: ootRow(oot, 'naive', lead, 'all') }
  const pred = {
    s: ootRow(oot, 'served', lead, 'all', 'predicted'),
    n: ootRow(oot, 'naive', lead, 'all', 'predicted'),
  }
  const inMl = inSampleMedian(oot, 'ml', lead)
  const inNaive = inSampleMedian(oot, 'naive', lead)
  const h = (r: typeof actual.s) => (r?.med_abs_err_h != null ? `${r.med_abs_err_h.toFixed(1)} h` : '-')
  if (!actual.s?.published || !actual.n?.published) return null
  return (
    <div className="rounded-md border border-border bg-muted/20 px-4 py-3">
      <div className="grid grid-cols-1 gap-3 text-xs tabular-nums md:grid-cols-3">
        <div>
          <div className="text-muted-foreground">24-48 h, bucketed by true lead (out of time)</div>
          <div className="mt-0.5 text-sm">
            served <span className="font-semibold">{h(actual.s)}</span>, naive{' '}
            <span className="font-semibold">{h(actual.n)}</span>
          </div>
        </div>
        <div>
          <div className="text-muted-foreground">24-48 h, bucketed by the lead the model reports</div>
          <div className="mt-0.5 text-sm">
            served <span className="font-semibold">{h(pred.s)}</span>, naive{' '}
            <span className="font-semibold">{h(pred.n)}</span>
          </div>
        </div>
        <div>
          <div className="text-muted-foreground">
            Nightly scoreboard, true lead, in-sample ({oot.in_sample?.run_ts ? day(oot.in_sample.run_ts) : 'latest'})
          </div>
          <div className="mt-0.5 text-sm">
            ML row <span className="font-semibold">{inMl != null ? `${inMl.toFixed(1)} h` : '-'}</span>, naive{' '}
            <span className="font-semibold">{inNaive != null ? `${inNaive.toFixed(1)} h` : '-'}</span>
          </div>
        </div>
      </div>
      <p className="mt-2 text-[11px] leading-relaxed text-muted-foreground">
        The in-sample headline survives out of time when vessels are grouped by how long they really
        had left. Grouped by what the model said, which is all a user can do, naive and served are
        about level at 24-48 h, and the served ETA wins clearly at short leads and overall.
      </p>
    </div>
  )
}

export function OutOfTimeCard() {
  const { data, isLoading } = useEtaOot()
  const [type, setType] = React.useState<(typeof TYPES)[number][0]>('all')
  const [basis, setBasis] = React.useState<Basis>('actual')

  return (
    <Card>
      <CardHeader className="gap-3">
        <div>
          <CardTitle className="flex flex-wrap items-center gap-2 text-base">
            Out-of-time validation
            <span className="rounded border border-sky-500/30 bg-sky-500/10 px-1.5 py-px text-[9px] font-semibold uppercase leading-none text-sky-300">
              dated research result{data?.available && data.run_date ? `, ${data.run_date}` : ''}
            </span>
          </CardTitle>
          <p className="mt-1 max-w-3xl text-xs text-muted-foreground">
            The same pipeline the weekly retrain runs, trained only on arrivals before a cutoff and
            scored once on arrivals after it. Not a live number: it was produced on the run date
            above and changes only when the experiment is re-run. Intervals are 95%, resampling
            whole voyages, because the hourly samples of one approach are not independent.
          </p>
        </div>
        {data?.available && (
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Target type">
            {TYPES.map(([id, label]) => (
              <button
                key={id}
                type="button"
                aria-pressed={type === id}
                onClick={() => setType(id)}
                className={`rounded px-2 py-1 text-xs transition-colors ${
                  type === id ? 'bg-primary/20 text-primary' : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Bucket by">
            <span className="text-[10px] uppercase tracking-wide text-muted-foreground/60">bucket by</span>
            {(
              [
                ['actual', 'True lead', 'How long the vessel really had left: the scoreboard framing, paired across models'],
                ['predicted', 'Served lead', 'The lead each model itself reports: what a user sees at decision time'],
              ] as const
            ).map(([id, label, hint]) => (
              <button
                key={id}
                type="button"
                title={hint}
                aria-pressed={basis === id}
                onClick={() => setBasis(id)}
                className={`rounded px-2 py-1 text-xs transition-colors ${
                  basis === id ? 'bg-primary/20 text-primary' : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                {label}
              </button>
            ))}
          </div>
          </div>
        )}
      </CardHeader>
      <CardContent className="space-y-4">
        {isLoading ? (
          <ChartSkeleton className="h-64" />
        ) : !data || !data.available ? (
          <EmptyState message="No out-of-time result has been generated yet." />
        ) : (
          <>
            <Setup oot={data} />
            <VersusInSample oot={data} />
            <Table oot={data} type={type} basis={basis} />
            <Chart oot={data} type={type} basis={basis} />
            <div className="space-y-1 text-[11px] leading-relaxed text-muted-foreground/80">
              <p>
                {basis === 'actual'
                  ? 'Buckets are by true remaining time, so every model is scored on the same rows and the 95% intervals are paired. Conditioning on the outcome flatters naive at short lead: a vessel that really has under 6 h left is almost always one naive also calls close.'
                  : 'Buckets are by each model’s own ETA, so the rows differ between models and no interval is shown; differences of a few tenths of an hour are within noise. This is the decision-time view: when naive says under 6 h the median miss is ' + (ootRow(data, 'naive', '0-6h', 'all', 'predicted')?.med_abs_err_h?.toFixed(1) ?? '-') + ' h.'}{' '}
                A bucket is shown only with at least{' '}
                {data.publish_floor?.min_voyages} voyages and {data.publish_floor?.min_samples?.toLocaleString()}{' '}
                samples; below that the cell reads “too few”.
              </p>
              {data.notes.map((n) => (
                <p key={n}>{n}</p>
              ))}
              {Object.keys(data.champion_map).length > 0 && (
                <p>
                  Cells where ML earned promotion on the pre-cutoff hold-out:{' '}
                  {Object.entries(data.champion_map)
                    .map(([cell, target]) => `${cell.replace('|', ' ')} (${target})`)
                    .join(', ')}
                  .
                </p>
              )}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  )
}
