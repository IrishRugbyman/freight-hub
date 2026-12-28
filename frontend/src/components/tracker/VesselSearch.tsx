import { useEffect, useState } from 'react'
import { Search } from 'lucide-react'
import { useVesselSearch, type Vessel } from '@/lib/api'

const DEBOUNCE_MS = 200

/** Finds any ship on the map, including those the current filters hide. */
export function VesselSearch({ onSelect }: { onSelect: (v: Vessel) => void }) {
  const [text, setText] = useState('')
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  // Enter pressed before the answer arrived: open the first result when it does.
  const [pending, setPending] = useState(false)

  const wanted = text.trim()
  useEffect(() => {
    const t = setTimeout(() => setQuery(wanted), DEBOUNCE_MS)
    return () => clearTimeout(t)
  }, [wanted])

  const { data, isError } = useVesselSearch(query)
  const ready = wanted !== '' && query === wanted && data !== undefined
  const results = ready ? data : []

  function pick(v: Vessel) {
    onSelect(v)
    setText('')
    setQuery('')
    setOpen(false)
    setPending(false)
  }

  useEffect(() => {
    if (!pending || !ready) return
    if (data[0]) pick(data[0])
    else setPending(false)
  }) // runs on each render while an Enter is waiting for its answer

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      if (results.length === 0) return
      setOpen(true)
      setActive((i) => (i + (e.key === 'ArrowDown' ? 1 : results.length - 1)) % results.length)
    } else if (e.key === 'Enter') {
      if (!ready) setPending(wanted !== '')
      else if (results[active]) pick(results[active])
    } else if (e.key === 'Escape' && (open || text)) {
      e.stopPropagation() // closes the list, not the ship panel
      setOpen(false)
      setText('')
      setPending(false)
    }
  }

  return (
    <div className="relative">
      <div className="flex items-center gap-1.5 rounded-md bg-secondary px-2 py-1.5 text-sm">
        <Search size={12} className="shrink-0 text-muted-foreground" />
        <input
          value={text}
          onChange={(e) => {
            setText(e.target.value)
            setActive(0)
            setPending(false)
            setOpen(true)
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setTimeout(() => setOpen(false), 150)}
          onKeyDown={onKeyDown}
          role="combobox"
          aria-expanded={open && ready}
          aria-controls="ship-results"
          aria-activedescendant={open && results[active] ? `ship-${results[active].mmsi}` : undefined}
          aria-label="Find a ship"
          placeholder="Name, IMO, destination"
          className="w-full bg-transparent text-sm outline-none placeholder:text-muted-foreground/60"
        />
      </div>
      {open && wanted !== '' && (ready || isError) && (
        <div
          id="ship-results"
          role="listbox"
          className="absolute left-0 top-full z-[1200] mt-1 max-h-80 w-full overflow-y-auto rounded-md border border-border bg-card shadow-xl"
        >
          {results.length === 0 && (
            <div className="px-3 py-2 text-xs text-muted-foreground">
              {isError ? 'Search unavailable' : 'No ship heard in the last 24 h matches'}
            </div>
          )}
          {results.map((v, i) => (
            <button
              key={v.mmsi}
              id={`ship-${v.mmsi}`}
              type="button"
              role="option"
              aria-selected={i === active}
              tabIndex={-1}
              ref={i === active ? (el) => el?.scrollIntoView({ block: 'nearest' }) : undefined}
              onMouseDown={() => pick(v)}
              className={`flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-muted ${i === active ? 'bg-muted' : ''}`}
            >
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm font-medium">{v.name ?? `MMSI ${v.mmsi}`}</span>
                {v.destination && (
                  <span className="block truncate text-[10px] text-muted-foreground">to {v.destination}</span>
                )}
              </span>
              <span className="shrink-0 text-[10px] text-muted-foreground">{v.segment}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
