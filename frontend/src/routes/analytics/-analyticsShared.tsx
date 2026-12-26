// Shared helpers and constants used across multiple analytics tab modules.
// Card-local-only helpers stay co-located in their tab file.

import { useNavigate } from '@tanstack/react-router'
import { Skeleton } from '@/components/ui/skeleton'
import { AIS_PROVIDER } from '@/lib/aisSource'

export function fmt(s: string): string {
  return s.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())
}

/** Pulse placeholder shaped like a chart/panel, swapped in while data loads. */
export function ChartSkeleton({ className = 'h-40' }: { className?: string }) {
  return <Skeleton className={`w-full ${className}`} />
}

export function EmptyState({ message }: { message: string }) {
  return (
    <div className="flex h-40 items-center justify-center text-sm text-muted-foreground">
      {message}
    </div>
  )
}

/** Why a strait's chart is empty: the feed hears nothing there, so zero would be a false reading. */
export const noShipData = (cp: string) =>
  `No ship data at ${fmt(cp)}: the ${AIS_PROVIDER} network hears no ships there`

export const TOOLTIP_STYLE = {
  background: 'var(--card)',
  border: '1px solid var(--border)',
  fontSize: 12,
}

export const LEGEND_STYLE = { fontSize: 11 }

/** Navigate to the tracker with a vessel selected, centred on it when a position is known. */
export function useGoToTracker() {
  const navigate = useNavigate()
  return (mmsi: number, lat?: number | null, lon?: number | null) => {
    const search: Record<string, unknown> = { mmsi }
    if (lat != null && lon != null) { search.lat = lat; search.lon = lon }
    navigate({ to: '/tracker', search: search as never })
  }
}
