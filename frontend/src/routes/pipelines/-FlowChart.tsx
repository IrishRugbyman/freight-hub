import { useMemo, useState } from 'react'
import { usePipelineFlow } from '@/lib/api'
import { Skeleton } from '@/components/ui/skeleton'
import { dayLabel, flowLabel } from '@/lib/pipelines'
import { COMMODITY } from '@/lib/status'

const W = 288
const H = 84
const TOP = 4
const BOTTOM = 16 // room for the years

const time = (iso: string) => Date.parse(`${iso}T00:00:00Z`)

/** Daily flow over the history we hold. A gap of over 10 days breaks the line. */
export function FlowChart({ id }: { id: string }) {
  const { data, isLoading, isError } = usePipelineFlow(id)
  const [hover, setHover] = useState<number | null>(null)

  const plot = useMemo(() => {
    if (!data || data.dates.length < 2) return null
    const ts = data.dates.map(time)
    const t0 = ts[0]
    const t1 = ts[ts.length - 1]
    const lo = Math.min(0, ...data.net_gwh_d)
    const hi = Math.max(1, ...data.net_gwh_d)
    const x = (t: number) => ((t - t0) / (t1 - t0)) * W
    const y = (v: number) => TOP + ((hi - v) / (hi - lo)) * (H - TOP - BOTTOM)
    let path = ''
    ts.forEach((t, i) => {
      const jump = i === 0 || t - ts[i - 1] > 10 * 86_400_000
      path += `${jump ? 'M' : 'L'}${x(t).toFixed(1)},${y(data.net_gwh_d[i]).toFixed(1)}`
    })
    const years = []
    for (let yr = new Date(t0).getUTCFullYear() + 1; time(`${yr}-01-01`) < t1; yr++) {
      const at = x(time(`${yr}-01-01`))
      if (at > 4 && at < W - 24) years.push({ yr, at })
    }
    return { ts, t0, t1, x, y, path, years }
  }, [data])

  if (isLoading) return <Skeleton className="h-[84px] w-full" />
  if (isError || !data || !plot) {
    return <p className="text-[11px] text-muted-foreground">The flow history could not be loaded.</p>
  }

  const move = (e: React.PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect()
    const t = plot.t0 + ((e.clientX - box.left) / box.width) * (plot.t1 - plot.t0)
    let best = 0
    plot.ts.forEach((v, i) => { if (Math.abs(v - t) < Math.abs(plot.ts[best] - t)) best = i })
    setHover(best)
  }
  const i = hover ?? data.dates.length - 1

  return (
    <div>
      <div className="mb-1 flex justify-between text-[10px] tabular-nums text-muted-foreground" aria-live="off">
        <span>{dayLabel(data.dates[i])}</span>
        <span className="text-foreground">{flowLabel(data.net_gwh_d[i])}</span>
      </div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="block w-full touch-pan-y"
        role="img"
        aria-label={`Daily flow from ${dayLabel(data.dates[0])} to ${dayLabel(data.dates[data.dates.length - 1])}`}
        onPointerMove={move}
        onPointerDown={move}
        onPointerLeave={() => setHover(null)}
      >
        <rect width={W} height={H} fill="transparent" />
        {plot.years.map(({ yr, at }) => (
          <g key={yr} className="text-muted-foreground">
            <line x1={at} x2={at} y1={TOP} y2={H - BOTTOM} stroke="currentColor" strokeOpacity={0.15} />
            <text x={at + 2} y={H - 4} fontSize={9} fill="currentColor">{yr}</text>
          </g>
        ))}
        <line x1={0} x2={W} y1={plot.y(0)} y2={plot.y(0)} stroke="currentColor" strokeOpacity={0.35} />
        <path d={plot.path} fill="none" stroke={COMMODITY.gas.hex} strokeWidth={1.25} strokeLinejoin="round" />
        {hover != null && (
          <g className="text-foreground">
            <line x1={plot.x(plot.ts[i])} x2={plot.x(plot.ts[i])} y1={TOP} y2={H - BOTTOM} stroke="currentColor" strokeOpacity={0.5} />
            <circle cx={plot.x(plot.ts[i])} cy={plot.y(data.net_gwh_d[i])} r={3} fill={COMMODITY.gas.hex} />
          </g>
        )}
      </svg>
    </div>
  )
}
