import { Suspense, lazy } from 'react'
import { createFileRoute } from '@tanstack/react-router'
import { Loader2 } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { useDispersion, useDispersionLive } from '@/lib/api'
import { dataAge } from '@/lib/dataAge'

export const Route = createFileRoute('/dispersion')({ component: DispersionPage })

const LiveDispersionChart = lazy(() =>
  import('./-DispersionCharts').then((m) => ({ default: m.LiveDispersionChart }))
)
const EquityChart = lazy(() =>
  import('./-DispersionCharts').then((m) => ({ default: m.EquityChart }))
)
const DispersionOverlayChart = lazy(() =>
  import('./-DispersionCharts').then((m) => ({ default: m.DispersionOverlayChart }))
)

function StatCard({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <Card>
      <CardContent className="pt-5 pb-4">
        <p className="text-xs text-muted-foreground">{label}</p>
        <p className="text-xl font-mono font-semibold mt-0.5">{value}</p>
        {sub && <p className="text-xs text-muted-foreground mt-0.5">{sub}</p>}
      </CardContent>
    </Card>
  )
}

function ChartSkeleton({ height = 220 }: { height?: number }) {
  return <div style={{ height }} className="animate-pulse rounded bg-muted/40" />
}

function DispersionPage() {
  const { data: live, isLoading: liveLoading } = useDispersionLive()
  const { data: backtest, isLoading: btLoading, isError: btError } = useDispersion()

  return (
    <div className="max-w-6xl mx-auto px-4 sm:px-6 py-8 space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Fleet Dispersion</h1>
        <p className="text-sm text-muted-foreground mt-1">
          Two separate things on one page. Above: the live geographic dispersion of the fleet
          this site tracks. Below: a research archive, a Capesize 5TC FFA backtest on a
          licensed historical dataset that ends in December 2025. No live trading signal is
          computed from the AIS series, and the two are not the same measurement.
        </p>
      </div>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm">
            Live AIS fleet dispersion
            {(() => {
              const last = live && live.length ? live[live.length - 1].date : null
              const age = dataAge(last, 2)
              return (
                <span className={`ml-2 text-xs font-normal ${age.stale ? 'text-amber-400' : 'text-muted-foreground'}`}>
                  {age.text}
                </span>
              )
            })()}
          </CardTitle>
        </CardHeader>
        <CardContent>
          {liveLoading ? (
            <div className="flex items-center gap-2 text-muted-foreground text-sm py-4">
              <Loader2 size={14} className="animate-spin" /> Loading live dispersion...
            </div>
          ) : (
            <Suspense fallback={<ChartSkeleton />}>
              <LiveDispersionChart rows={live ?? []} />
            </Suspense>
          )}
          <p className="text-xs text-muted-foreground mt-2">
            Dispersion = mean great-circle distance (nm) of each vessel from the fleet centroid.
            High = fleet spread out; low = concentrated. Refreshed daily by the ais-collector service.
            Terrestrial AIS from 2026-06-09, with no data from 2026-08-06 to 2026-09-08 (upstream feed outage).
          </p>
        </CardContent>
      </Card>

      <div>
        <h2 className="text-sm font-semibold">
          Research archive: Capesize 5TC FFA backtest, mean reversion
          <span className="ml-2 px-1.5 py-0.5 rounded text-[10px] font-medium border border-border text-muted-foreground align-middle">
            not live
          </span>
        </h2>
        <p className="text-xs text-muted-foreground mt-1 mb-3">
          {backtest && backtest.equity.length > 0
            ? `Data ends ${backtest.equity[backtest.equity.length - 1].date}. `
            : ''}
          The 5TC forward curve and the historical vessel-dispersion series are a one-off licensed
          extract, not an ingested feed, so this backtest cannot be extended. Parameters are fixed
          from the original prototype rather than fitted, and there is no separate holdout period.
        </p>
        {btLoading && (
          <div className="flex items-center gap-2 text-muted-foreground text-sm py-4">
            <Loader2 size={14} className="animate-spin" /> Loading backtest...
          </div>
        )}
        {btError && <p className="text-destructive text-sm">Failed to load backtest data.</p>}
        {backtest && (
          <div className="space-y-4">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <StatCard label="Sharpe ratio" value={backtest.stats.sharpe.toFixed(2)} sub={`${backtest.stats.n_years.toFixed(0)}y, fixed params`} />
              <StatCard label="Ann. return" value={`$${(backtest.stats.ann_return / 1000).toFixed(0)}k/unit-yr`} sub="$/day per unit position" />
              <StatCard label="Max drawdown" value={`$${(backtest.stats.max_drawdown / 1000).toFixed(0)}k`} />
              <StatCard label="Hit rate" value={`${(backtest.stats.hit_rate * 100).toFixed(0)}%`} sub={`${backtest.stats.n_trades} trades`} />
            </div>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">Cumulative P&L ($/day-unit, net of costs)</CardTitle>
              </CardHeader>
              <CardContent>
                <Suspense fallback={<ChartSkeleton height={200} />}>
                  <EquityChart equity={backtest.equity} />
                </Suspense>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">5TC FFA price vs fleet dispersion (the traded signal)</CardTitle>
              </CardHeader>
              <CardContent>
                <Suspense fallback={<ChartSkeleton height={200} />}>
                  <DispersionOverlayChart price5tc={backtest.price_5tc} avgDisp={backtest.avg_dispersion} />
                </Suspense>
                <p className="text-xs text-muted-foreground mt-2">
                  Strategy: fade dispersion extremes vs 120d mean (mean reversion).
                  High dispersion = fleet spread, easy to match cargo - bearish. Low = concentrated - bullish.
                </p>
              </CardContent>
            </Card>
          </div>
        )}
      </div>
    </div>
  )
}
