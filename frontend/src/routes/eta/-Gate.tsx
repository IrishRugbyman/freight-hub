// The gate: which estimate is served in each case, and the live evidence it was decided on.
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { useEtaGate } from '@/lib/api'
import { GATE_KINDS, GATE_LEADS, gateCase, gateEvidence } from '@/lib/etaPage'
import { ChartSkeleton } from '../analytics/-analyticsShared'

const SERVED = {
  model: { label: 'Model', cls: 'bg-violet-500/15 text-violet-300 border-violet-500/30' },
  naive: { label: 'Distance / speed', cls: 'bg-muted/30 text-muted-foreground border-border' },
  none: { label: 'No time given', cls: 'border-dashed border-border text-muted-foreground' },
} as const

export function GateCard() {
  const { data } = useEtaGate()
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">What is served, and why</CardTitle>
        <p className="max-w-3xl text-xs text-muted-foreground">
          {data
            ? `Decided on ${data.decided_on} from ${data.n_calls.toLocaleString()} live calls that arrived. `
            : ''}
          This table rules the nightly record that the live score counts, which a fixed test judges on 8
          February 2027. The list above already uses a newer model for ports: on 708 port calls of 26
          November to 11 December 2026 that it was not trained on, its median error was 1.2 h, against 2.0 h for
          this table&apos;s choices. Those calls came from the ship feed used until 24 December. In
          this table, the older model keeps a case only if its average error on the same calls is lower than distance over
          speed (p below 0.05 after correcting for every case tested) and its typical error is no worse.
          Each box shows the model&apos;s average error minus that of distance over speed, with a 95%
          range; the columns are the time left by distance over speed. The model&apos;s answer is still logged where it is not served, so it can earn a case back.
        </p>
      </CardHeader>
      <CardContent>
        {!data ? (
          <ChartSkeleton className="h-48" />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] table-fixed border-separate border-spacing-1 text-xs tabular-nums">
              <thead>
                <tr className="text-left text-muted-foreground">
                  <th className="w-40 font-medium">Going to</th>
                  {GATE_LEADS.map((l) => (
                    <th key={l} className="px-2 font-medium">
                      {l}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {GATE_KINDS.map(([kind, label]) => (
                  <tr key={kind}>
                    <th className="pr-2 text-left align-top font-medium">{label}</th>
                    {GATE_LEADS.map((lead) => {
                      const c = gateCase(data, kind, lead)
                      const s = SERVED[(c?.served ?? 'naive') as keyof typeof SERVED]
                      return (
                        <td key={lead} className={`rounded border px-2 py-1.5 align-top ${s.cls}`}>
                          <div className="font-semibold">{s.label}</div>
                          <div className="mt-0.5 text-[10px] text-muted-foreground">{gateEvidence(c)}</div>
                        </td>
                      )
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
