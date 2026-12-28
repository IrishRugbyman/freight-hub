import { useMemo } from 'react'
import type { MapVessel } from '@/lib/api'
import { colorFor, SEGMENTS_BY_KIND } from '@/lib/segments'
import { classKey } from '@/lib/vesselLook'

type KindGroup = { kind: string; label: string; total: number; rows: { segment: string; key: string; n: number }[] }

/** Vessel counts by kind and size. Each row, and each heading, switches its ships on or off. */
export function CountsPanel({
  vessels,
  hidden,
  onHiddenChange,
}: {
  /** Every ship the filters let through, switched off or not. */
  vessels: MapVessel[]
  hidden: ReadonlySet<string>
  onHiddenChange: (h: Set<string>) => void
}) {
  const groups = useMemo((): KindGroup[] => {
    const counts = new Map<string, number>()
    for (const v of vessels) counts.set(classKey(v), (counts.get(classKey(v)) ?? 0) + 1)

    return (['tanker', 'bulk'] as const)
      .map((kind) => {
        const rows = SEGMENTS_BY_KIND[kind]
          .map((segment) => {
            const key = classKey({ kind, segment })
            return { segment, key, n: counts.get(key) ?? 0 }
          })
          .filter((r) => r.n > 0)
        const label = kind === 'tanker' ? 'Tankers' : 'Bulk carriers'
        return { kind, label, total: rows.reduce((s, r) => s + r.n, 0), rows }
      })
      .filter((g) => g.total > 0)
  }, [vessels])

  /** Show these rows if any is off, otherwise switch them all off. */
  function toggle(keys: string[]) {
    const next = new Set(hidden)
    const show = keys.some((k) => next.has(k))
    for (const k of keys) {
      if (show) next.delete(k)
      else next.add(k)
    }
    onHiddenChange(next)
  }

  const shown = useMemo(() => vessels.filter((v) => !hidden.has(classKey(v))).length, [vessels, hidden])

  if (!groups.length && hidden.size === 0) return <div className="p-3 text-xs text-muted-foreground">No vessels</div>

  return (
    <div className="max-h-[45vh] overflow-y-auto py-2">
      {groups.map((g, gi) => {
        const allOff = g.rows.every((r) => hidden.has(r.key))
        return (
          <div key={g.kind} className={gi > 0 ? 'border-t border-border pt-2 mt-1' : ''}>
            <button
              type="button"
              aria-pressed={!allOff}
              onClick={() => toggle(g.rows.map((r) => r.key))}
              className={`flex w-full items-center justify-between px-3 pb-1 text-xs text-muted-foreground hover:text-foreground ${allOff ? 'opacity-50' : ''}`}
            >
              <span className="font-medium">{g.label}</span>
              <span className="font-mono tabular-nums">{g.total}</span>
            </button>
            <ul>
              {g.rows.map((r) => {
                const off = hidden.has(r.key)
                return (
                  <li key={r.key}>
                    <button
                      type="button"
                      aria-pressed={!off}
                      title={off ? 'Show on the map' : 'Hide from the map'}
                      onClick={() => toggle([r.key])}
                      className={`flex w-full items-center gap-2 px-3 py-0.5 text-left text-xs hover:bg-muted/40 ${off ? 'opacity-40' : ''}`}
                    >
                      <span
                        className="inline-block h-2 w-2 shrink-0 rounded-sm"
                        style={{ background: colorFor(g.kind, r.segment) }}
                      />
                      <span className={`flex-1 text-foreground/80 ${off ? 'line-through' : ''}`}>{r.segment}</span>
                      <span className="font-mono tabular-nums">{r.n}</span>
                    </button>
                  </li>
                )
              })}
            </ul>
          </div>
        )
      })}
      <div className="mt-2 flex items-center justify-between border-t border-border px-3 pt-2 text-xs font-medium tabular-nums">
        <span>{hidden.size > 0 ? `${shown} of ${vessels.length} shown` : `${vessels.length} total`}</span>
        {hidden.size > 0 && (
          <button type="button" onClick={() => onHiddenChange(new Set())} className="text-primary hover:underline">
            Show all
          </button>
        )}
      </div>
    </div>
  )
}
