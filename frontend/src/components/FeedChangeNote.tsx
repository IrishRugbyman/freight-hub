import type { ReactNode } from 'react'
import { useChokepoints } from '@/lib/api'
import { AIS_PROVIDER } from '@/lib/aisSource'
import { feedNoteDue, lostRegions } from '@/lib/feedChange'

/** Says that the ship feed changed, and which regions went silent with it. */
export function FeedChangeNote({ children }: { children?: ReactNode }) {
  const { data } = useChokepoints()
  if (!feedNoteDue()) return null
  const lost = lostRegions(data ?? [])
  return (
    <div
      role="note"
      className="mb-4 rounded-md border border-border bg-muted/30 px-3 py-2 text-xs leading-relaxed text-muted-foreground"
    >
      <span className="font-medium text-foreground">New ship feed since 24 December 2026.</span>{' '}
      {AIS_PROVIDER} hears about 2,500 of our ships an hour, the previous feed about 4,300, and in other
      places. Counts before and after that date do not compare. {children}
      {lost.length > 0 && <> No longer heard: {lost.join(', ')}.</>}
    </div>
  )
}
