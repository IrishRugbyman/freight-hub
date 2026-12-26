import { createFileRoute } from '@tanstack/react-router'
import { FeedChangeNote } from '@/components/FeedChangeNote'
import { Card, CardContent } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { useBrief } from '@/lib/api'
import { briefAge, groupItems } from '@/lib/brief'
import { formatUtc } from '@/lib/time'
import { HeldBackCard, MethodNote, MovesCard, NormalCard, UnjudgedCard } from './brief/-Sections'

export const Route = createFileRoute('/brief')({ component: BriefPage })

function BriefPage() {
  const { data, isLoading, isError } = useBrief()
  const age = briefAge(data?.as_of)

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-6xl space-y-5 px-4 py-6">
        <header className="space-y-2">
          <h1 className="text-xl font-semibold tracking-tight">Daily brief</h1>
          <p className="max-w-3xl text-sm text-muted-foreground">
            What changed in the last 24 hours of AIS, ranked by how far it sits from its own trailing
            baseline. A drop that comes from the feed going quiet is held back as coverage, never
            reported as a move.
          </p>
          {data?.available && (
            <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
              <span>
                As of <span className="font-medium text-foreground">{formatUtc(data.as_of)}</span>
              </span>
              <span>
                Window {formatUtc(data.window_start)} to {formatUtc(data.window_end, { suffix: false })}
              </span>
              <span className={age.stale ? 'text-amber-400/90' : undefined}>
                {age.stale ? `stale, computed ${age.text}` : age.text}
              </span>
            </p>
          )}
        </header>

        {isLoading && (
          <div className="space-y-3" aria-busy>
            <Skeleton className="h-24 w-full" />
            <Skeleton className="h-40 w-full" />
          </div>
        )}

        {isError && (
          <Card>
            <CardContent className="p-4 text-sm text-destructive">
              The brief could not be loaded. The API may be restarting; this page retries on its own.
            </CardContent>
          </Card>
        )}

        {data && !data.available && (
          <Card>
            <CardContent className="p-4 text-sm text-muted-foreground">
              No brief has been computed yet. It is written by the hourly analytics pass, so the first
              one appears after the next run.
            </CardContent>
          </Card>
        )}

        {data?.available && <Body data={data} />}
      </div>
    </div>
  )
}

function Body({ data }: { data: NonNullable<ReturnType<typeof useBrief>['data']> }) {
  const g = groupItems(data.items)
  const cov = data.coverage
  return (
    <>
      {cov && !cov.ok && (
        <div
          role="status"
          className="rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-400"
        >
          <p className="font-medium">AIS coverage is thin in this window.</p>
          <p className="text-xs">{cov.reason}. No item below is reported as a move.</p>
        </div>
      )}
      {cov?.ok && (
        <p className="text-xs text-muted-foreground">
          Coverage good: {Math.round((cov.cadence ?? 0) * 24)} of 24 hourly buckets heard, vessel-snapshots{' '}
          {cov.ratio != null ? `${cov.ratio.toFixed(2)}x` : 'n/a'} of usual, {cov.usable_days} of{' '}
          {data.params.baseline_days} baseline days usable.
        </p>
      )}
      <FeedChangeNote>
        Only days on the new feed count as usual here, and an item is judged once it has{' '}
        {data.params.min_baseline_days} of them.
      </FeedChangeNote>
      {data.items.length === 0 ? (
        <Card>
          <CardContent className="p-4 text-sm text-muted-foreground">
            The brief ran but found nothing to report: no item has data in this window.
          </CardContent>
        </Card>
      ) : (
        <>
          <MovesCard
            items={g.signals}
            coverageOk={cov?.ok ?? false}
            anyJudged={g.signals.length + g.normal.length > 0}
          />
          <NormalCard items={g.normal} />
          <UnjudgedCard items={g.unjudged} />
          <HeldBackCard items={g.suppressed} />
        </>
      )}
      <MethodNote data={data} />
    </>
  )
}
