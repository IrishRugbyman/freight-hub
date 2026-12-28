import { useMemo } from 'react'
import type { MapVessel } from '@/lib/api'
import { shipBounds, type Bbox } from '@/lib/bounds'
import { regionLabel, regionShort } from '@/lib/regions'

const CHIP =
  'shrink-0 rounded-full border border-border bg-card/90 px-2.5 py-1 text-[11px] text-foreground/90 shadow backdrop-blur-sm hover:bg-muted'

/** Shortcuts to the places where there are ships: at world zoom they pile up on a few coasts. */
export function RegionBar({
  vessels,
  onGo,
}: {
  vessels: MapVessel[]
  /** Null: the whole world. */
  onGo: (bbox: Bbox | null) => void
}) {
  const chips = useMemo(() => {
    const byRegion = new Map<string, MapVessel[]>()
    for (const v of vessels) {
      if (!v.region) continue
      const list = byRegion.get(v.region)
      if (list) list.push(v)
      else byRegion.set(v.region, [v])
    }
    return [...byRegion]
      .map(([region, ships]) => ({ region, n: ships.length, bbox: shipBounds(ships) }))
      .sort((a, b) => b.n - a.n)
  }, [vessels])

  if (chips.length === 0) return null
  return (
    <nav aria-label="Go to a region" className="flex gap-1.5 overflow-x-auto pb-1 [scrollbar-width:none]">
      <button type="button" className={CHIP} onClick={() => onGo(null)}>
        World
      </button>
      {chips.map((c) => (
        <button key={c.region} type="button" className={CHIP} title={regionLabel(c.region)} onClick={() => onGo(c.bbox)}>
          {regionShort(c.region)} <span className="font-mono tabular-nums text-muted-foreground">{c.n}</span>
        </button>
      ))}
    </nav>
  )
}
