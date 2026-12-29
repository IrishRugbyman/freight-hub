import type { ReactNode } from 'react'
import { X } from 'lucide-react'
import type { PipelineSegment } from '@/lib/api'
import {
  capacityLabel, contractLabel, dayLabel, flowLabel, lengthLabel, placesLabel, routeNote, yearlyPaceBcm,
} from '@/lib/pipelines'
import { statusSource } from '@/lib/pipelineStatus'
import { FlowChart } from './-FlowChart'
import { CommodityDot, EventText, StateBadge } from './-PipelineParts'

function Fact({ label, children }: { label: string; children: ReactNode }) {
  if (!children) return null
  return (
    <>
      <dt className="text-muted-foreground/70">{label}</dt>
      <dd className="min-w-0 break-words text-foreground/80">{children}</dd>
    </>
  )
}

function Flow({ p }: { p: PipelineSegment }) {
  const f = p.flow
  if (!f) return null
  return (
    <section className="mt-3 border-t border-border/40 pt-2">
      <div className="text-xs font-medium text-foreground">Measured flow: {flowLabel(f.week_gwh_d)}</div>
      <p className="mb-2 mt-0.5 text-[11px] leading-snug text-muted-foreground">
        Average of the week to {dayLabel(f.latest_date)}, {f.where}.
        {Math.abs(f.week_gwh_d) >= 0.05 && <> About {yearlyPaceBcm(f.week_gwh_d).toFixed(1)} bcm a year at this pace.</>}
        {f.year_ago_gwh_d != null && <> A year earlier: {flowLabel(f.year_ago_gwh_d).replace('No flow', 'no flow')}.</>}
      </p>
      <FlowChart key={p.id} id={p.id} />
      <p className="mt-1 text-[10px] text-muted-foreground/70">Source: ENTSOG Transparency Platform</p>
    </section>
  )
}

function Source({ href, children }: { href: string; children: string }) {
  return (
    <a href={href} target="_blank" rel="noreferrer" className="text-primary hover:underline">{children}</a>
  )
}

/** What was reported, when, and where to read it. */
function Status({ p }: { p: PipelineSegment }) {
  return (
    <section className="mt-3 border-t border-border/40 pt-2 text-[11px] leading-snug text-muted-foreground">
      <p>Status: {p.status_source === 'report' && p.status_date ? `public report, ${dayLabel(p.status_date)}` : statusSource(p)}.</p>
      {p.evidence_text && <p className="mt-0.5 text-foreground/80">{p.evidence_text}</p>}
      <p className="mt-0.5 flex flex-wrap gap-x-3">
        {p.evidence_url && <Source href={p.evidence_url}>Read the report</Source>}
        {p.wiki_url && <Source href={p.wiki_url}>History and sources</Source>}
      </p>
    </section>
  )
}

export function PipelineCard({ p, onClose }: { p: PipelineSegment; onClose: () => void }) {
  const thisYear = new Date().getUTCFullYear()
  return (
    <div className="max-h-[82%] md:max-h-[65%] shrink-0 overflow-y-auto border-b border-border/60 bg-muted/20 p-3">
      <div className="mb-2 flex items-start justify-between gap-2">
        <h2 className="text-sm font-semibold leading-snug text-foreground">{p.name}</h2>
        <button
          onClick={onClose}
          aria-label="Close"
          title="Close (Esc)"
          className="-m-1 shrink-0 rounded p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
        >
          <X size={14} />
        </button>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <CommodityDot commodity={p.commodity} />
        <StateBadge p={p} />
        <span className="text-muted-foreground">{capacityLabel(p)}</span>
      </div>
      <div className="mt-1.5 text-xs text-muted-foreground">
        {placesLabel(p)}
      </div>
      {p.events.length > 0 && (
        <ul className="mt-2 space-y-2">
          {p.events.map((e) => (
            <li key={e.start + e.description} className={`rounded border p-2 ${e.end ? 'border-border/60' : 'border-red-500/20 bg-red-500/5'}`}>
              <EventText event={e} />
            </li>
          ))}
        </ul>
      )}
      <Flow p={p} />
      <Status p={p} />
      <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 border-t border-border/40 pt-2 text-[11px]">
        <Fact label="Operator">{p.operator}</Fact>
        <Fact label="Owner">{p.owner}</Fact>
        <Fact label="Length">{lengthLabel(p)}</Fact>
        <Fact label={p.in_service && p.in_service > thisYear ? 'Planned for' : 'In service since'}>{p.in_service}</Fact>
        <Fact label="Contract">{contractLabel(p.commercial_state)}</Fact>
        <Fact label="States">{p.states_served}</Fact>
        <Fact label="Route">{routeNote(p)}</Fact>
        <Fact label="Also listed as">{p.also_listed_as.join(', ')}</Fact>
      </dl>
    </div>
  )
}
