// Sections of the daily brief: moves, within-normal table, unjudged and coverage-held items.
import { useState } from 'react'
import { AlertTriangle, TrendingDown, TrendingUp } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import type { BriefItem, BriefResponse } from '@/lib/api'
import {
  baselineText,
  formatDelta,
  formatValue,
  formatZ,
  itemTitle,
  signalSentence,
} from '@/lib/brief'
import { regionShort } from '@/lib/regions'

const KIND_NAME: Record<string, string> = {
  transits: 'Transits',
  queue: 'Queues',
  laden_share: 'Laden share',
  events: 'Events',
}

function Details({ item }: { item: BriefItem }) {
  const d = item.details as { by_direction?: Record<string, number>; top_regions?: Record<string, number> }
  const parts: string[] = []
  if (d.by_direction) {
    for (const [k, n] of Object.entries(d.by_direction)) parts.push(`${n} ${k.replace('_', ' ')}`)
  }
  if (d.top_regions) {
    for (const [k, n] of Object.entries(d.top_regions)) parts.push(`${regionShort(k)} ${n}`)
  }
  if (parts.length === 0) return null
  return <p className="mt-1 text-[11px] text-muted-foreground">{parts.join(' | ')}</p>
}

function MoveCard({ item }: { item: BriefItem }) {
  const down = item.direction === 'down'
  const Icon = down ? TrendingDown : TrendingUp
  return (
    <li className="min-w-0 rounded-md border border-border bg-muted/20 p-3">
      <div className="flex items-start justify-between gap-2">
        <h3 className="min-w-0 text-sm font-medium">{itemTitle(item)}</h3>
        <span
          className={`flex shrink-0 items-center gap-1 text-xs font-semibold tabular-nums ${
            down ? 'text-destructive' : 'text-primary'
          }`}
        >
          <Icon size={14} aria-hidden /> z {formatZ(item.z)}
        </span>
      </div>
      <p className="mt-1 text-2xl font-semibold tabular-nums">
        {formatValue(item.kind, item.value)}
        <span className="ml-1.5 text-xs font-normal text-muted-foreground">{item.unit}</span>
      </p>
      <p className="mt-0.5 text-xs text-muted-foreground">{signalSentence(item)}</p>
      <p className="text-[11px] text-muted-foreground/80">Baseline: {baselineText(item)}</p>
      <Details item={item} />
    </li>
  )
}

export function MovesCard({
  items,
  coverageOk,
  anyJudged,
}: {
  items: BriefItem[]
  coverageOk: boolean
  /** Whether some item had enough comparable days: without one, "nothing moved" is not a finding. */
  anyJudged: boolean
}) {
  let none =
    'Nothing moved beyond its usual range in this window. That is a finding: every item below sits inside its trailing band.'
  if (!coverageOk) {
    none =
      'Nothing can be called a move: the AIS feed was too thin in this window to tell a change in traffic from a change in listening. See the held-back items below.'
  } else if (!anyJudged) {
    none = 'Nothing can be called a move yet: no item has enough days to compare with.'
  }
  return (
    <Card>
      <CardHeader className="p-4 pb-2">
        <CardTitle className="text-base">What moved</CardTitle>
      </CardHeader>
      <CardContent className="p-4 pt-0">
        {items.length > 0 ? (
          <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {items.map((i) => (
              <MoveCard key={`${i.kind}:${i.key}`} item={i} />
            ))}
          </ul>
        ) : (
          <p className="text-sm text-muted-foreground">{none}</p>
        )}
      </CardContent>
    </Card>
  )
}

function Row({ item, muted }: { item: BriefItem; muted?: boolean }) {
  return (
    <tr className={`border-b border-border/40 ${muted ? 'text-muted-foreground' : ''}`}>
      <td className="py-1.5 pr-3">
        <span className="mr-1.5 text-[10px] uppercase tracking-wide text-muted-foreground/70">
          {KIND_NAME[item.kind] ?? item.kind}
        </span>
        {itemTitle(item)}
      </td>
      <td className="py-1.5 pr-3 text-right tabular-nums">{formatValue(item.kind, item.value)}</td>
      <td className="py-1.5 pr-3 text-right tabular-nums text-muted-foreground">
        {formatValue(item.kind, item.baseline_median)}
      </td>
      <td className="py-1.5 pr-3 text-right tabular-nums">{formatDelta(item.kind, item.delta)}</td>
      <td className="py-1.5 text-right tabular-nums">{formatZ(item.z)}</td>
    </tr>
  )
}

function Table({ items, muted }: { items: BriefItem[]; muted?: boolean }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[460px] text-xs">
        <thead>
          <tr className="border-b border-border text-left text-muted-foreground">
            <th className="py-1 pr-3 font-medium">Item</th>
            <th className="py-1 pr-3 text-right font-medium">Now</th>
            <th className="py-1 pr-3 text-right font-medium">Usual</th>
            <th className="py-1 pr-3 text-right font-medium">Delta</th>
            <th className="py-1 text-right font-medium">z</th>
          </tr>
        </thead>
        <tbody>
          {items.map((i) => (
            <Row key={`${i.kind}:${i.key}`} item={i} muted={muted} />
          ))}
        </tbody>
      </table>
    </div>
  )
}

const NORMAL_PREVIEW = 12

export function NormalCard({ items }: { items: BriefItem[] }) {
  const [all, setAll] = useState(false)
  if (items.length === 0) return null
  const shown = all ? items : items.slice(0, NORMAL_PREVIEW)
  return (
    <Card>
      <CardHeader className="p-4 pb-2">
        <CardTitle className="text-base">Within the usual range</CardTitle>
      </CardHeader>
      <CardContent className="p-4 pt-0">
        <p className="mb-2 text-xs text-muted-foreground">
          Ranked by distance from usual, nearest the threshold first.
        </p>
        <Table items={shown} />
        {items.length > NORMAL_PREVIEW && (
          <button
            type="button"
            onClick={() => setAll((a) => !a)}
            aria-expanded={all}
            className="mt-2 rounded px-2 py-1 text-xs text-primary hover:underline"
          >
            {all ? 'Show fewer' : `Show all ${items.length}`}
          </button>
        )}
      </CardContent>
    </Card>
  )
}

export function UnjudgedCard({ items }: { items: BriefItem[] }) {
  if (items.length === 0) return null
  return (
    <Card>
      <CardHeader className="p-4 pb-2">
        <CardTitle className="text-base">Not judged</CardTitle>
      </CardHeader>
      <CardContent className="space-y-1 p-4 pt-0">
        <p className="mb-2 text-xs text-muted-foreground">
          Too little history or too few vessels for a baseline. Shown as measured, never scored.
        </p>
        <ul className="space-y-1 text-xs">
          {items.map((i) => (
            <li key={`${i.kind}:${i.key}`} className="flex flex-wrap justify-between gap-x-3">
              <span>
                {itemTitle(i)}: <span className="tabular-nums">{formatValue(i.kind, i.value)}</span>
              </span>
              <span className="text-muted-foreground">{i.reason}</span>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  )
}

export function HeldBackCard({ items }: { items: BriefItem[] }) {
  if (items.length === 0) return null
  return (
    <Card className="border-amber-500/30">
      <CardHeader className="p-4 pb-2">
        <CardTitle className="flex items-center gap-2 text-base">
          <AlertTriangle size={15} className="text-amber-400" aria-hidden />
          Held back: coverage, not a move
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 p-4 pt-0">
        <p className="text-xs text-muted-foreground">
          These items changed, or may have, but the AIS feed that measures them was not heard well
          enough to say whether ships changed or only our listening did.
        </p>
        <ul className="space-y-2">
          {items.map((i) => (
            <li key={`${i.kind}:${i.key}`} className="rounded border border-border bg-muted/20 p-2 text-xs">
              <div className="flex flex-wrap justify-between gap-x-3">
                <span className="font-medium">{itemTitle(i)}</span>
                <span className="tabular-nums text-muted-foreground">
                  {formatValue(i.kind, i.value)} vs usual {formatValue(i.kind, i.baseline_median)}
                </span>
              </div>
              <p className="mt-0.5 text-amber-400/90">{i.reason}</p>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  )
}

export function MethodNote({ data }: { data: BriefResponse }) {
  const p = data.params
  return (
    <p className="max-w-3xl text-[11px] leading-relaxed text-muted-foreground/80">
      Each item is the last {p.window_hours} hours compared with the same window on each of the
      previous {p.baseline_days} days (median and scaled MAD, so an outage day or a one-off storm does
      not move the baseline). A move needs a robust z of at least {p.signal_z} and a raw change large
      enough to matter. A window is held back when fewer than {Math.round(p.cadence_min * p.window_hours)} of{' '}
      {p.window_hours} hourly buckets were heard or vessel-snapshots fall under{' '}
      {Math.round(p.vessels_min_ratio * 100)}% of usual, and baseline days that were themselves thin are
      dropped. A region heard at under {Math.round(p.region_collapse_ratio * 100)}% of its usual level is
      held back too, since AIS alone cannot tell a dead receiver from a real stop. Coverage is measured
      from the hourly fleet density, which counts every snapshot of every vessel.
    </p>
  )
}
