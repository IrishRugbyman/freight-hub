import { ReferenceLine } from 'recharts'
import { FEED_CHANGED_ON } from '@/lib/feedChange'

/** Marks the change of ship feed on a daily chart. Nothing is drawn if the day is not on the axis. */
export function FeedChangeLine({
  short = false,
  yAxisId,
}: {
  /** The axis holds "MM-DD" instead of the full date. */
  short?: boolean
  yAxisId?: string
}) {
  return (
    <ReferenceLine
      x={short ? FEED_CHANGED_ON.slice(5) : FEED_CHANGED_ON}
      yAxisId={yAxisId}
      stroke="#94a3b8"
      strokeDasharray="4 3"
      label={{ value: 'new feed', position: 'insideTopRight', fontSize: 9, fill: '#94a3b8' }}
    />
  )
}
