import { memo } from 'react'
import type { PipelineSegment, PipelinesResponse } from '@/lib/api'
import { capacityLabel, eventsByYear, isDisrupted, lengthLabel, oilRate } from '@/lib/pipelines'
import { CommodityDot, EventText, StateBadge } from './-PipelineParts'

function Empty({ children }: { children: string }) {
  return <div className="px-6 py-12 text-center text-xs text-muted-foreground">{children}</div>
}

const PipelineRow = memo(function PipelineRow({ p, selected, onSelect }: {
  p: PipelineSegment
  selected: boolean
  onSelect: (id: string) => void
}) {
  const facts = [capacityLabel(p), lengthLabel(p)].filter(Boolean).join(' · ')
  return (
    <button
      onClick={() => onSelect(p.id)}
      aria-pressed={selected}
      className={`w-full border-b border-l-2 border-b-border/20 px-3 py-2.5 text-left transition-colors ${
        selected ? 'border-l-primary bg-primary/10' : 'border-l-transparent hover:bg-muted/30'
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className={`truncate text-xs font-medium leading-snug ${isDisrupted(p) ? 'text-foreground' : 'text-foreground/70'}`}>
            {p.name}
          </div>
          <div className="mt-0.5 flex items-center gap-2 text-[10px] text-muted-foreground/60">
            <CommodityDot commodity={p.commodity} />
            {facts && <span>{facts}</span>}
            {p.geometry === 'none' && <span>not on the map</span>}
          </div>
        </div>
        <div className="mt-0.5 shrink-0"><StateBadge p={p} /></div>
      </div>
    </button>
  )
})

export const PipelineList = memo(function PipelineList({ pipelines, selectedId, onSelect }: {
  pipelines: PipelineSegment[]
  selectedId: string | null
  onSelect: (id: string) => void
}) {
  if (pipelines.length === 0) return <Empty>No pipelines match.</Empty>
  return pipelines.map((p) => <PipelineRow key={p.id} p={p} selected={p.id === selectedId} onSelect={onSelect} />)
})

/** What stopped since 2021 and has not come back, with what is in the sum and what is not. */
function LostCapacity({ lost }: { lost: PipelinesResponse['lost_capacity'] }) {
  return (
    <div className="border-b border-border/40 px-3 py-2.5 text-[11px] leading-relaxed text-muted-foreground">
      <div className="text-xs font-medium text-foreground">
        Lost since {lost.since.slice(0, 4)}, not back: {lost.gas_bcm_yr} bcm/yr of gas, {oilRate(lost.oil_mbd)} of oil
      </div>
      <p>As sized by the recorded events: {lost.counted.join(', ')}.</p>
      {lost.left_out.length > 0 && (
        <details className="mt-0.5">
          <summary className="cursor-pointer">Offline but not counted: {lost.left_out.length}</summary>
          <p>
            {lost.left_out.join(', ')}. They closed earlier, never opened, or have no recorded size for the outage.
          </p>
        </details>
      )}
    </div>
  )
}

export const EventTimeline = memo(function EventTimeline({ pipelines, lost, selectedId, onSelect }: {
  pipelines: PipelineSegment[]
  lost: PipelinesResponse['lost_capacity']
  selectedId: string | null
  onSelect: (id: string) => void
}) {
  const years = eventsByYear(pipelines)
  return (
    <>
      <LostCapacity lost={lost} />
      {years.length === 0 && <Empty>No recorded events for these pipelines.</Empty>}
      {years.map(({ year, items }) => (
        <section key={year}>
          <h3 className="sticky top-0 border-b border-border/40 bg-background px-3 py-1 text-[11px] font-semibold text-foreground">
            {year}
          </h3>
          {items.map(({ pipeline, event }) => (
            <button
              key={pipeline.id + event.start + event.description}
              onClick={() => onSelect(pipeline.id)}
              aria-pressed={pipeline.id === selectedId}
              className={`w-full border-b border-l-2 border-b-border/20 px-3 py-2 text-left ${
                pipeline.id === selectedId ? 'border-l-primary bg-primary/10' : 'border-l-transparent hover:bg-muted/30'
              }`}
            >
              <div className="text-xs font-medium text-foreground">{pipeline.name}</div>
              <EventText event={event} />
            </button>
          ))}
        </section>
      ))}
      {years.length > 0 && (
        <p className="px-3 py-3 text-[10px] text-muted-foreground/70">
          Events in the World Monitor dataset, the latest from {years[0].items[0].event.start.slice(0, 4)}. Not a full history.
        </p>
      )}
    </>
  )
})
