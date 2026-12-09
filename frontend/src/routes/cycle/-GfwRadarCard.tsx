import { AlertTriangle, ExternalLink, Loader2 } from 'lucide-react'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { useCycleRadar } from '@/lib/api'
import { radarBars, radarEmptyReason, radarFilterNote, unmatchedPct } from '@/lib/cycle'
import { TOOLTIP_STYLE } from '../analytics/-analyticsShared'

/** The licence credit. Shown on every surface that carries a GFW number. */
export function GfwAttribution({ label, url }: { label: string; url: string | null | undefined }) {
  if (!label) return null
  const text = (
    <>
      {label}
      <ExternalLink size={10} />
    </>
  )
  return url ? (
    <a
      href={url}
      target="_blank"
      rel="noreferrer noopener"
      className="inline-flex items-center gap-1 underline decoration-dotted hover:text-foreground"
    >
      {text}
    </a>
  ) : (
    <span>{label}</span>
  )
}

/**
 * Hormuz radar detections: one bar per full-coverage pass on the 6-day orbit repeat.
 * Deliberately a category axis of discrete passes, never a time line: the gaps between
 * passes are not data.
 */
export function GfwRadarCard() {
  const { data, isLoading, isError } = useCycleRadar('hormuz')

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">{data?.label ?? 'Strait of Hormuz'}: radar detections</CardTitle>
        <p className="text-xs text-muted-foreground">
          Sentinel-1 radar, full-coverage passes on one 6-day orbit repeat. One bar per pass.
        </p>
      </CardHeader>
      <CardContent className="space-y-3">
        {isLoading ? (
          <div className="flex h-[200px] items-center gap-2 text-sm text-muted-foreground">
            <Loader2 size={14} className="animate-spin" /> Loading radar passes...
          </div>
        ) : isError || !data ? (
          <p className="py-8 text-center text-sm text-destructive">Failed to load the radar passes.</p>
        ) : (
          <RadarBody data={data} />
        )}
        <p className="text-[11px] text-muted-foreground">
          <GfwAttribution
            label={data?.attribution ?? 'Powered by Global Fishing Watch'}
            url={data?.attribution_url ?? 'https://globalfishingwatch.org'}
          />
        </p>
      </CardContent>
    </Card>
  )
}

function RadarBody({ data }: { data: NonNullable<ReturnType<typeof useCycleRadar>['data']> }) {
  const empty = radarEmptyReason(data)
  const bars = radarBars(data.passes)
  const pct = unmatchedPct(data.passes)

  return (
    <>
      {empty ? (
        <p className="py-8 text-center text-sm text-muted-foreground">{empty}</p>
      ) : (
        <>
          <ResponsiveContainer width="100%" height={200}>
            <BarChart data={bars} margin={{ top: 5, right: 8, bottom: 0, left: -8 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
              <XAxis dataKey="label" tick={{ fontSize: 10 }} />
              <YAxis tick={{ fontSize: 10 }} width={40} />
              <Tooltip contentStyle={TOOLTIP_STYLE} />
              <Bar dataKey="matched" name="matched to AIS" stackId="d" fill="#38bdf8" isAnimationActive={false} />
              <Bar dataKey="unmatched" name="no AIS match" stackId="d" fill="#a78bfa" isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
            <span>
              <span className="mr-1 inline-block h-2 w-2 rounded-sm bg-sky-400" />
              matched to AIS
            </span>
            <span>
              <span className="mr-1 inline-block h-2 w-2 rounded-sm bg-violet-400" />
              no AIS match{pct != null ? ` (${pct}% of detections shown)` : ''}
            </span>
          </div>
        </>
      )}
      <p className="text-xs text-muted-foreground">{radarFilterNote(data)}</p>
      <p className="text-xs text-muted-foreground">{data.definition}</p>
      <p className="flex gap-1.5 text-xs text-amber-400/90">
        <AlertTriangle size={13} className="mt-0.5 shrink-0" />
        {data.caveat}
      </p>
      <p className="text-[11px] text-muted-foreground">
        {data.as_of ? `Latest pass ${data.as_of}, ${data.lag_days} days behind. ` : ''}
        {data.source_label}.
      </p>
    </>
  )
}
