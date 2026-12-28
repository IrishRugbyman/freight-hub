import {
  CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import { Loader2 } from 'lucide-react'
import { useStraitHistory } from '@/lib/api'
import { STRAIT_TYPES } from '@/lib/straits'
import { regionLabel } from '@/lib/regions'

/**
 * Ships a day through one strait, from IMF PortWatch and not from our own AIS. The credit under
 * the chart is required wherever these numbers show.
 */
export function StraitChart({ strait, years, height = 260 }: {
  strait: string
  years: number
  height?: number
}) {
  const { data, isLoading } = useStraitHistory(strait, years)

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground" style={{ height }}>
        <Loader2 size={14} className="animate-spin" /> Loading {regionLabel(strait)}...
      </div>
    )
  }
  if (!data?.points.length) {
    return (
      <p className="py-10 text-center text-sm text-muted-foreground">
        No PortWatch data for {regionLabel(strait)} right now.
      </p>
    )
  }
  return (
    <>
      <ResponsiveContainer width="100%" height={height}>
        <LineChart data={data.points} margin={{ top: 5, right: 8, bottom: 0, left: -8 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
          <XAxis dataKey="date" tick={{ fontSize: 10 }} minTickGap={60} />
          <YAxis tick={{ fontSize: 10 }} width={48} />
          <Tooltip
            contentStyle={{ background: 'var(--card)', border: '1px solid var(--border)', fontSize: 12 }}
            labelFormatter={(d) => `Week to ${d}, ships a day`}
          />
          <Legend wrapperStyle={{ fontSize: 11 }} />
          {STRAIT_TYPES.map((t) => (
            <Line
              key={t.key}
              type="monotone"
              dataKey={t.key}
              name={t.label}
              stroke={t.color}
              strokeWidth={1.4}
              dot={false}
              isAnimationActive={false}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
      <p className="mt-2 text-xs text-muted-foreground">
        Average ships a day, both directions, week by week to{' '}
        {data.points[data.points.length - 1].date}. Ships sailing with AIS off are missing.{' '}
        <a
          href={data.source_url}
          target="_blank"
          rel="noreferrer noopener"
          className="underline decoration-dotted hover:text-foreground"
        >
          {data.source_label}
        </a>
      </p>
    </>
  )
}
