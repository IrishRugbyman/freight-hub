// The live ledger score: every ETA issued since the ledger started, scored on arrival.
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { useEtaLedger, type EtaLedgerCell, type EtaLedgerResponse } from '@/lib/api'
import { etaMethodLabel, formatSigned, ledgerState } from '@/lib/etaPage'
import { formatUtc } from '@/lib/time'
import { ChartSkeleton, EmptyState } from '../analytics/-analyticsShared'

const SLICE_LABEL: Record<string, string> = {
  reported_destination: 'Reported destination',
  candidate: 'Guessed port',
  passage: 'Chokepoint passage',
  chokepoint: 'Chokepoints',
  port: 'Ports',
  destination: 'Reported destination',
  'eta-physics': 'Physics',
  'eta-ml-raw': 'ML (raw hours)',
  'eta-ml-logratio': 'ML (ratio to physics)',
  'eta-naive': 'Distance / speed',
  all: 'All calls',
}

function sliceLabel(key: string): string {
  return SLICE_LABEL[key] ?? (key.startsWith('eta-') ? etaMethodLabel(key.slice(4)) : key)
}

function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-md border border-border bg-muted/20 px-3 py-2">
      <div className="text-[10px] uppercase tracking-wide text-muted-foreground">{label}</div>
      <div className="mt-0.5 text-lg font-semibold tabular-nums">{value}</div>
      {sub && <div className="text-[10px] text-muted-foreground">{sub}</div>}
    </div>
  )
}

function SliceTable({
  title,
  cells,
  nominal,
  minN,
  showIssued,
  showRate = false,
}: {
  title: string
  cells: EtaLedgerCell[]
  nominal: number
  minN: number
  showIssued: boolean
  showRate?: boolean
}) {
  if (cells.length === 0) return null
  return (
    <div>
      <p className="mb-1 text-xs font-medium text-muted-foreground">{title}</p>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[520px] text-xs tabular-nums">
          <thead>
            <tr className="border-b border-border text-left text-muted-foreground">
              <th className="py-1 pr-3 font-medium">Slice</th>
              {showIssued && <th className="py-1 pr-3 text-right font-medium">Issued</th>}
              <th className="py-1 pr-3 text-right font-medium">Arrived</th>
              <th className="py-1 pr-3 text-right font-medium">Expired</th>
              {showRate && <th className="py-1 pr-3 text-right font-medium">Arrival rate</th>}
              <th className="py-1 pr-3 text-right font-medium">Median |err|</th>
              <th className="py-1 pr-3 text-right font-medium">Naive</th>
              <th className="py-1 pr-3 text-right font-medium">Bias</th>
              <th className="py-1 text-right font-medium">Coverage (nominal {Math.round(nominal * 100)}%)</th>
            </tr>
          </thead>
          <tbody>
            {cells.map((c) => (
              <tr key={c.key} className="border-b border-border/40">
                <td className="py-1 pr-3">{sliceLabel(c.key)}</td>
                {showIssued && (
                  <td className="py-1 pr-3 text-right text-muted-foreground">
                    {c.n_issued != null ? c.n_issued.toLocaleString() : '-'}
                  </td>
                )}
                <td className="py-1 pr-3 text-right">{c.n_arrived.toLocaleString()}</td>
                <td className="py-1 pr-3 text-right text-muted-foreground">{c.n_expired.toLocaleString()}</td>
                {showRate && (
                  <td className="py-1 pr-3 text-right">
                    {c.arrival_rate != null ? `${(c.arrival_rate * 100).toFixed(0)}%` : '-'}
                  </td>
                )}
                {c.published ? (
                  <>
                    <td className="py-1 pr-3 text-right font-semibold">{c.med_abs_err_h?.toFixed(1)}h</td>
                    <td className="py-1 pr-3 text-right text-muted-foreground">
                      {c.naive_med_abs_err_h != null ? `${c.naive_med_abs_err_h.toFixed(1)}h` : '-'}
                    </td>
                    <td className="py-1 pr-3 text-right text-muted-foreground">{formatSigned(c.bias_h)}</td>
                    <td className="py-1 text-right">
                      {c.interval_coverage != null ? `${(c.interval_coverage * 100).toFixed(0)}%` : '-'}
                    </td>
                  </>
                ) : (
                  <td colSpan={4} className="py-1 text-right text-muted-foreground/70">
                    fewer than {minN} arrivals: not scored yet
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function Body({ data }: { data: EtaLedgerResponse }) {
  const state = ledgerState(data)
  if (state === 'unavailable') {
    return <EmptyState message="The forecast ledger cannot be read right now. Nothing is shown rather than a stale score." />
  }
  if (state === 'empty') {
    return (
      <div className="rounded-md border border-dashed border-border px-4 py-6 text-sm text-muted-foreground">
        <p className="font-medium text-foreground/90">The ledger has not logged an ETA yet.</p>
        <p className="mt-1">
          This record restarted on 2026-11-09 with a stricter arrival definition. The daily
          pass writes each ETA being served into the ledger before it can have arrived.
          First scores are expected after vessels reach the
          targets they were issued for, from a few hours later for short leads. Until then this
          section shows no figures.
        </p>
      </div>
    )
  }
  const o = data.by_call_kind.find((c) => c.key === 'reported_destination') ?? null
  return (
    <div className="space-y-5">
      <p className="text-xs text-muted-foreground">
        This record starts {formatUtc(data.started_at)}, when a port arrival began to require a
        stop of at least 2 h inside the port area; earlier calls stay in the ledger, uncounted.
        No backfill, no edits: a call is written before its outcome exists and scored once. Errors
        cover calls whose target the vessel reached. A call for a target it never reached expires.
        A port the crew reported and a port guessed from the vessel's heading are different claims,
        so they are scored apart and the headline below is reported destinations only.
      </p>
      {data.n_excluded > 0 && (
        <p className="text-xs text-muted-foreground">
          Only calls for a vessel heard within the hour before issue are counted. That became a
          condition for issuing an ETA on {formatUtc(data.signal_rule_from)}; the{' '}
          {data.n_excluded.toLocaleString()} earlier calls made from an older position are left out,
          whether they turned out right or wrong.
        </p>
      )}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label="Issued" value={data.n_issued.toLocaleString()} />
        <Stat label="Scored on arrival" value={data.n_arrived.toLocaleString()} />
        <Stat label="Expired, no arrival" value={data.n_expired.toLocaleString()} sub="kept, never dropped" />
        <Stat label="Awaiting outcome" value={data.n_pending.toLocaleString()} />
      </div>
      {state === 'pending' ? (
        <p className="rounded-md border border-dashed border-border px-4 py-3 text-sm text-muted-foreground">
          {data.n_issued.toLocaleString()} ETAs are logged and none has been scored yet. First scores
          are expected after arrivals; no error figure is shown until a slice has {data.min_n} of them.
        </p>
      ) : (
        o && (
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" aria-label="Reported destination calls">
            <Stat
              label="Reported dest., median |err|"
              value={o.published && o.med_abs_err_h != null ? `${o.med_abs_err_h.toFixed(1)}h` : '-'}
              sub={o.published ? undefined : `needs ${data.min_n} arrivals`}
            />
            <Stat
              label="Naive, same calls"
              value={o.naive_med_abs_err_h != null ? `${o.naive_med_abs_err_h.toFixed(1)}h` : '-'}
            />
            <Stat label="Bias" value={o.published ? formatSigned(o.bias_h) : '-'} sub="negative = too early" />
            <Stat
              label="Interval coverage"
              value={o.interval_coverage != null ? `${(o.interval_coverage * 100).toFixed(0)}%` : '-'}
              sub={`nominal ${Math.round(data.nominal_coverage * 100)}%`}
            />
          </div>
        )
      )}
      <SliceTable
        title="By what is forecast"
        cells={data.by_call_kind}
        nominal={data.nominal_coverage}
        minN={data.min_n}
        showIssued
        showRate
      />
      <SliceTable title="By lead bucket at issue" cells={data.by_lead} nominal={data.nominal_coverage} minN={data.min_n} showIssued />
      <SliceTable title="By target type" cells={data.by_target_type} nominal={data.nominal_coverage} minN={data.min_n} showIssued={false} />
      <SliceTable title="By serving model" cells={data.by_model} nominal={data.nominal_coverage} minN={data.min_n} showIssued />
    </div>
  )
}

export function LedgerScoreCard() {
  const { data, isLoading } = useEtaLedger()
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2 text-base">
          Live score
          <span className="rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-px text-[9px] font-semibold uppercase leading-none text-emerald-300">
            out-of-sample
          </span>
        </CardTitle>
        <p className="max-w-3xl text-xs text-muted-foreground">
          Each night&apos;s ETAs are written to a forecast ledger and scored when the vessel arrives,
          so this is the only number on the page nobody could have tuned against. The hourly updates
          in between are shown above but not scored. Error is
          predicted minus actual hours; coverage is the share of arrivals inside the P10 to P90
          interval, which is built to hold 80%.
        </p>
      </CardHeader>
      <CardContent>{isLoading || !data ? <ChartSkeleton className="h-40" /> : <Body data={data} />}</CardContent>
    </Card>
  )
}
