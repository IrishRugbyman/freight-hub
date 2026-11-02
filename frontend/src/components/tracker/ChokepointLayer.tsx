import { Rectangle, Tooltip } from 'react-leaflet'
import { useChokepoints } from '@/lib/api'
import { regionLabel } from '@/lib/regions'

/** Draws each region bbox with a live vessel count label. */
export function ChokepointLayer() {
  const { data } = useChokepoints()
  if (!data) return null
  return (
    <>
      {data.map((c) => (
        <Rectangle
          key={c.region}
          bounds={c.bbox}
          pathOptions={
            c.has_coverage
              ? { color: '#38bdf8', weight: 1, fillOpacity: c.total > 0 ? 0.06 : 0 }
              : { color: '#64748b', weight: 1, dashArray: '4 4', fillOpacity: 0 }
          }
        >
          <Tooltip direction="center" permanent className="chokepoint-label">
            {c.has_coverage
              ? `${regionLabel(c.region)} · ${c.total}`
              : `${regionLabel(c.region)} · no terrestrial AIS coverage`}
          </Tooltip>
        </Rectangle>
      ))}
    </>
  )
}
