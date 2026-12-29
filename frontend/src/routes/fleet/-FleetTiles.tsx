import type { ReactNode } from 'react'
import { Activity, AlertTriangle, Shield, ShieldAlert } from 'lucide-react'
import type { FleetKPIs } from '@/lib/api'
import type { FleetSearch } from '@/lib/fleet'
import { RISK_TEXT, riskScoreClass } from '@/lib/status'

function Tile({ label, value, sub, color, icon, onClick }: {
  label: string
  value: string
  sub: string
  color?: string
  icon?: ReactNode
  onClick?: () => void
}) {
  const body = (
    <>
      <span className="flex items-center gap-1.5 whitespace-nowrap text-[10px] font-medium text-muted-foreground">
        {icon}
        {label}
      </span>
      <span className={`mt-0.5 block text-xl font-semibold tabular-nums ${color ?? 'text-foreground'}`}>{value}</span>
      <span className="block whitespace-nowrap text-[10px] text-muted-foreground">{sub}</span>
    </>
  )
  const look = 'min-w-[7rem] shrink-0 rounded-lg border border-border bg-muted/30 px-3 py-2 text-left'
  if (!onClick) return <div className={look}>{body}</div>
  return (
    <button onClick={onClick} className={`${look} transition-colors hover:bg-muted/60`}>
      {body}
    </button>
  )
}

/** Counts over every ship type. Each risk tile opens exactly the ships it counts. */
export function FleetTiles({ kpis, onOpen }: {
  kpis: FleetKPIs
  onOpen: (filter: Pick<FleetSearch, 'risk_min' | 'ofac_only'>) => void
}) {
  const n = (v: number) => v.toLocaleString('en-US')
  return (
    <div className="flex shrink-0 gap-2 overflow-x-auto border-b border-border/60 bg-background/80 px-4 py-2.5">
      <Tile
        label="In registry"
        value={n(kpis.total_registry)}
        sub={`Equasis, ${kpis.pct_scored.toFixed(0)}% scored`}
        icon={<Shield size={10} />}
      />
      <Tile
        label="Elevated" value={n(kpis.elevated)} sub="score 25 or more" color={RISK_TEXT.elevated}
        icon={<Activity size={10} />} onClick={() => onOpen({ risk_min: 25 })}
      />
      <Tile
        label="High risk" value={n(kpis.high_risk)} sub="score 50 or more" color={RISK_TEXT.high}
        icon={<ShieldAlert size={10} />} onClick={() => onOpen({ risk_min: 50 })}
      />
      <Tile
        label="Critical" value={n(kpis.critical)} sub="score 75 or more" color={RISK_TEXT.critical}
        icon={<AlertTriangle size={10} />} onClick={() => onOpen({ risk_min: 75 })}
      />
      <Tile
        label="OFAC" value={n(kpis.ofac_count)}
        sub={kpis.ofac_unregistered > 0 ? `sanctioned, ${n(kpis.ofac_unregistered)} not in registry` : 'sanctioned'}
        color="text-red-500" icon={<AlertTriangle size={10} />} onClick={() => onOpen({ ofac_only: true })}
      />
      {kpis.avg_risk_score != null && (
        <Tile
          label="Average score" value={kpis.avg_risk_score.toFixed(1)} sub="registry ships"
          color={riskScoreClass(kpis.avg_risk_score)}
        />
      )}
    </div>
  )
}
