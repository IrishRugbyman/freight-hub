import type { ReactNode } from 'react'
import { Link } from '@tanstack/react-router'
import { MapPin, X } from 'lucide-react'
import { useFleetShip, type FleetShip } from '@/lib/api'
import { heardLabel, typeLabel } from '@/lib/fleet'
import { regionLabel } from '@/lib/regions'
import { detentionClass, riskScoreClass } from '@/lib/status'
import { formatUtc } from '@/lib/time'
import { Skeleton } from '@/components/ui/skeleton'
import { mouColor } from './-FleetTable'

function Facts({ children }: { children: ReactNode }) {
  return <dl className="grid grid-cols-[6.5rem_1fr] gap-x-2 gap-y-1 text-[11px]">{children}</dl>
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  if (children == null || children === '' || children === false) return null
  return (
    <>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words text-foreground/90">{children}</dd>
    </>
  )
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-3 border-t border-border/60 pt-2">
      <h3 className="mb-1.5 text-[11px] font-semibold text-muted-foreground">{title}</h3>
      {children}
    </section>
  )
}

function RiskBlock({ ship }: { ship: FleetShip }) {
  const reasons = ship.risk_indicators ?? (ship.ofac_sanctioned ? ['OFAC SDN sanctioned vessel'] : [])
  return (
    <Block title="Risk score">
      <div className="flex items-baseline gap-1.5">
        <span className={`text-2xl font-semibold tabular-nums ${ship.risk_score != null ? riskScoreClass(ship.risk_score) : ''}`}>
          {ship.risk_score ?? 'Not scored'}
        </span>
        {ship.risk_score != null && <span className="text-[11px] text-muted-foreground">of 100</span>}
      </div>
      {reasons.length > 0 ? (
        <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-foreground/90">
          {reasons.map((r) => <li key={r}>{r}</li>)}
        </ul>
      ) : (
        ship.risk_score != null && <p className="mt-1 text-[11px] text-muted-foreground">No risk indicator found.</p>
      )}
      <p className="mt-1.5 text-[10px] leading-snug text-muted-foreground">
        Indicators worth a closer look, not proof of misconduct.
      </p>
    </Block>
  )
}

function Body({ ship, onOwner }: { ship: FleetShip; onOwner: (owner: string) => void }) {
  return (
    <>
      <p className="text-xs text-muted-foreground">
        {[typeLabel(ship), ship.flag, ship.year_built && `built ${ship.year_built}`].filter(Boolean).join(', ')}
      </p>
      {ship.mmsi != null && ship.lat != null && ship.lon != null && (
        <Link
          to="/tracker"
          search={{ mmsi: ship.mmsi, lat: ship.lat, lon: ship.lon }}
          className="mt-2 flex h-8 items-center justify-center gap-1.5 rounded border border-primary/40 bg-primary/10 text-xs font-medium text-primary hover:bg-primary/20"
        >
          <MapPin size={12} /> Show on the map
        </Link>
      )}
      <RiskBlock ship={ship} />
      <Block title="Position (AIS)">
        <Facts>
          <Fact label="Last heard">
            {ship.last_heard
              ? `${heardLabel(ship)}, ${formatUtc(ship.last_heard, { withTime: ship.lat != null })}`
              : 'Never by our ship feed'}
          </Fact>
          <Fact label="Region">{regionLabel(ship.region)}</Fact>
          <Fact label="Speed">{ship.sog != null && `${ship.sog.toFixed(1)} kn`}</Fact>
          <Fact label="Name on AIS">{ship.live_name !== ship.ship_name && ship.live_name}</Fact>
          <Fact label="MMSI">{ship.mmsi}</Fact>
          <Fact label="Size class">{ship.segment}</Fact>
        </Facts>
      </Block>
      {ship.in_registry ? (
        <>
          <Block title="Companies">
            <Facts>
              <Fact label="Owner">
                {ship.owner && (
                  <>
                    {ship.owner}
                    {ship.owner_ships > 1 && (
                      <button onClick={() => onOwner(ship.owner!)} className="ml-1.5 text-primary hover:underline">
                        {ship.owner_ships} ships
                      </button>
                    )}
                  </>
                )}
              </Fact>
              <Fact label="Ship manager">{ship.ship_manager}</Fact>
              <Fact label="Safety manager">{ship.ism_manager}</Fact>
              <Fact label="Insurer (P&I)">{ship.pi_club ?? 'None on record'}</Fact>
              <Fact label="Class society">{ship.class_society ?? 'Not known'}</Fact>
            </Facts>
          </Block>
          <Block title="Ship and inspections">
            <Facts>
              <Fact label="Status">{ship.ship_status}</Fact>
              <Fact label="Deadweight">{ship.dwt != null && `${ship.dwt.toLocaleString('en-US')} t`}</Fact>
              <Fact label="Gross tonnage">{ship.gross_tonnage?.toLocaleString('en-US')}</Fact>
              <Fact label="Call sign">{ship.call_sign}</Fact>
              <Fact label="Detained">
                {ship.detention_rate_pct != null && (
                  <span className={detentionClass(ship.detention_rate_pct)}>{ship.detention_rate_pct}% of inspections</span>
                )}
              </Fact>
              <Fact label="Flag, Paris">{ship.paris_mou && <span className={mouColor(ship.paris_mou)}>{ship.paris_mou} list</span>}</Fact>
              <Fact label="Flag, Tokyo">{ship.tokyo_mou && <span className={mouColor(ship.tokyo_mou)}>{ship.tokyo_mou} list</span>}</Fact>
              <Fact label="Flag, US">{ship.uscg_targeting}</Fact>
            </Facts>
          </Block>
          <p className="mt-3 text-[10px] text-muted-foreground">
            Registry data: Equasis, read {formatUtc(ship.fetched_ts, { withTime: false })}.
          </p>
        </>
      ) : (
        <p className="mt-3 border-t border-border/60 pt-2 text-[11px] leading-snug text-muted-foreground">
          On the OFAC sanctions list. We have no Equasis page for it yet, so owner, insurer and inspections are not known here.
        </p>
      )}
    </>
  )
}

/** One ship: beside the list on a desktop, over it on a phone. */
export function ShipCard({ imo, onClose, onOwner }: {
  imo: number
  onClose: () => void
  onOwner: (owner: string) => void
}) {
  const { data: ship, error, refetch } = useFleetShip(imo)
  const unknown = error?.message.startsWith('404')
  return (
    <aside
      aria-label="Ship details"
      className="absolute inset-0 z-20 overflow-y-auto bg-card p-3 md:static md:w-80 md:shrink-0 md:border-l md:border-border"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 className="break-words text-sm font-semibold">
            {ship ? ship.ship_name ?? 'Name unknown' : `IMO ${imo}`}
          </h2>
          {ship && <div className="font-mono text-[10px] text-muted-foreground">IMO {imo}</div>}
        </div>
        <button
          onClick={onClose} aria-label="Close" title="Close (Esc)"
          className="-m-1 shrink-0 rounded p-2 text-muted-foreground hover:bg-muted hover:text-foreground"
        >
          <X size={16} />
        </button>
      </div>
      {ship ? (
        <Body ship={ship} onOwner={onOwner} />
      ) : error ? (
        <p className="mt-3 text-xs text-muted-foreground">
          {unknown ? 'This ship is not in our registry.' : 'The ship could not be loaded. '}
          {!unknown && <button onClick={() => void refetch()} className="text-primary hover:underline">Try again</button>}
        </p>
      ) : (
        <div className="mt-3 space-y-2">
          {['w-2/3', 'w-full', 'w-1/2', 'w-5/6', 'w-3/4'].map((w) => <Skeleton key={w} className={`h-3 ${w}`} />)}
        </div>
      )}
    </aside>
  )
}
