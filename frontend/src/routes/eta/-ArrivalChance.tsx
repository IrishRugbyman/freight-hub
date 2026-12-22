// The chance beside each ETA: whether it can be believed, and what a wrong port costs.
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { useEtaArrivalProb, type EtaArrivalProbResponse } from '@/lib/api'
import { GATE_KINDS } from '@/lib/etaPage'
import { ChartSkeleton } from '../analytics/-analyticsShared'

const pct = (x: number) => `${Math.round(x * 100)}%`

type Band = EtaArrivalProbResponse['walk_forward']['all']['reliability'][number]

/** Too few calls to read a share from. */
const MIN_BAND = 30

function BandCell({ band }: { band: Band | undefined }) {
  if (!band || band.n < MIN_BAND) return <span className="text-muted-foreground/60">-</span>
  return (
    <>
      {pct(band.arrived)} <span className="text-[10px] text-muted-foreground/60">of {band.n.toLocaleString()}</span>
    </>
  )
}

function Calibration({ d }: { d: EtaArrivalProbResponse }) {
  const wf = d.walk_forward
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[520px] text-xs tabular-nums">
        <thead>
          <tr className="border-b border-border text-left text-muted-foreground">
            <th className="py-1.5 pr-3 font-medium">Stated chance</th>
            <th className="py-1.5 pr-3 font-medium">Arrived, all calls</th>
            {GATE_KINDS.map(([kind, label]) => (
              <th key={kind} className="py-1.5 pr-3 font-medium">
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {wf.all.reliability.map((b) => (
            <tr key={b.lo} className="border-b border-border/40">
              <td className="py-1.5 pr-3">
                {pct(b.lo)} to {pct(b.hi)}
              </td>
              <td className="py-1.5 pr-3 font-semibold">
                <BandCell band={b} />
              </td>
              {GATE_KINDS.map(([kind]) => (
                <td key={kind} className="py-1.5 pr-3">
                  <BandCell band={wf.by_kind[kind]?.reliability.find((x) => x.lo === b.lo)} />
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function WrongPort({ d }: { d: EtaArrivalProbResponse }) {
  const e = d.end_to_end
  const rows = [
    ['The nearest port listed', pct(e.nearest.right_port), e.nearest.end_to_end_med_abs_err_h],
    ['The likeliest port listed', pct(e.likeliest.right_port), e.likeliest.end_to_end_med_abs_err_h],
    ['The right port, had we known it', '-', e.likeliest.known_port_med_abs_err_h],
  ] as const
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[420px] text-xs tabular-nums">
        <thead>
          <tr className="border-b border-border text-left text-muted-foreground">
            <th className="py-1.5 pr-3 font-medium">ETA taken from</th>
            <th className="py-1.5 pr-3 text-right font-medium">Right port</th>
            <th className="py-1.5 text-right font-medium">Median error</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, right, err]) => (
            <tr key={label} className="border-b border-border/40">
              <td className="py-1.5 pr-3">{label}</td>
              <td className="py-1.5 pr-3 text-right">{right}</td>
              <td className="py-1.5 text-right font-semibold">{err.toFixed(1)}h</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function ArrivalChanceCard() {
  const { data } = useEtaArrivalProb()
  const crew = (relation: string) =>
    data?.walk_forward.crew_agreement.find((c) => c.kind === 'candidate' && c.relation === relation)?.arrived ?? 0
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Is it going there at all?</CardTitle>
        {data && (
          <p className="max-w-3xl text-xs text-muted-foreground">
            An ETA says when a ship arrives if it goes there, and most guessed ports are never reached. The
            chance beside each ETA comes mostly from the crew: a guessed port was reached{' '}
            {pct(crew('match'))} of the time when the crew reported it, and {pct(crew('elsewhere'))} when they
            reported another. Arrived means seen by our AIS before the ETA expired, so at ports we hear badly
            the true chance is higher.
          </p>
        )}
      </CardHeader>
      <CardContent className="space-y-6">
        {!data ? (
          <ChartSkeleton className="h-64" />
        ) : (
          <>
            <div>
              <h3 className="mb-1 text-sm font-medium">What was stated, and what happened</h3>
              <p className="mb-2 max-w-3xl text-xs text-muted-foreground">
                {data.walk_forward.all.n.toLocaleString()} calls, each scored by a fit on earlier calls only. If
                the chances are right, the share that arrived falls inside the stated band. Above 90% it did not,
                so the page shows nothing higher than &quot;&gt;90%&quot;. For straits and canals the chance is no
                better than the usual rate for that distance.
              </p>
              <Calibration d={data} />
            </div>
            <div>
              <h3 className="mb-1 text-sm font-medium">What a wrong port costs</h3>
              <p className="mb-2 max-w-3xl text-xs text-muted-foreground">
                The error against the ship&apos;s next port call, at any port, whether or not we forecast it,
                on the same{' '}
                {data.end_to_end.ship_nights_with_a_port_call.toLocaleString()} ship-nights. The other{' '}
                {(data.end_to_end.ship_nights - data.end_to_end.ship_nights_with_a_port_call).toLocaleString()} had
                no port call seen within {data.end_to_end.next_call_days} days. The right port was on the list{' '}
                {pct(data.end_to_end.true_port_listed)} of the time.
              </p>
              <WrongPort d={data} />
            </div>
          </>
        )}
      </CardContent>
    </Card>
  )
}
