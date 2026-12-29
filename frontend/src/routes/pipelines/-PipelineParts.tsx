import type { PipelineEvent, PipelineSegment } from '@/lib/api'
import { eventPeriod, eventSize, hasOpenEvent } from '@/lib/pipelines'
import { pipelineStatusLabel, pipelineStatusTooltip } from '@/lib/pipelineStatus'
import { COMMODITY, PIPELINE_STATE } from '@/lib/status'

export function StateBadge({ p }: { p: PipelineSegment }) {
  const open = hasOpenEvent(p)
  const label = pipelineStatusLabel(p.physical_state, p.data_source, open)
  const tip = pipelineStatusTooltip(p.physical_state, p.data_source, open)
  if (p.physical_state === 'offline' || p.physical_state === 'reduced') {
    return (
      <span
        title={tip}
        className={`rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${PIPELINE_STATE[p.physical_state].badge}`}
      >
        {label}
      </span>
    )
  }
  return (
    <span title={tip} className={`text-[10px] tracking-wide ${open ? 'text-foreground/80' : 'text-muted-foreground/60'}`}>
      {label}
    </span>
  )
}

export function CommodityDot({ commodity }: { commodity: string }) {
  const c = commodity === 'oil' ? COMMODITY.oil : COMMODITY.gas
  return (
    <span className={`inline-flex items-center gap-1 text-xs font-medium ${c.text}`}>
      <span className={`h-1.5 w-1.5 rounded-full ${c.dot}`} />
      {commodity}
    </span>
  )
}

export function EventText({ event }: { event: PipelineEvent }) {
  const size = eventSize(event)
  return (
    <>
      <div className="text-[10px] text-muted-foreground">
        {event.type && <span className="font-medium capitalize text-foreground/80">{event.type}. </span>}
        {eventPeriod(event)}
        {size && <>. {size}</>}
      </div>
      {event.description && <p className="mt-0.5 text-[11px] leading-relaxed text-foreground/80">{event.description}</p>}
    </>
  )
}
