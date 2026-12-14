import { Link } from '@tanstack/react-router'
import { X, Anchor, Navigation, ArrowLeftRight, TrendingUp, TrendingDown, Ship, AlertTriangle } from 'lucide-react'
import { useEquasis, useVesselState, useVoyages, useVesselBehavioralRisk, useVesselEta, useVesselDestination } from '@/lib/api'
import type { Vessel, VoyageEvent } from '@/lib/api'
import { EtaChip } from '@/components/EtaChip'
import { formatChance } from '@/lib/etaPage'
import { colorFor } from '@/lib/segments'
import { regionLabel } from '@/lib/regions'
import { formatAisEta, formatUtc, parseUtc } from '@/lib/time'

const NAV_LABELS: Record<number, string> = {
  0: 'Underway',
  1: 'At anchor',
  2: 'Not under command',
  3: 'Restricted manoeuvrability',
  4: 'Constrained by draught',
  5: 'Moored',
  6: 'Aground',
  7: 'Fishing',
  8: 'Underway (sail)',
  15: 'Unknown',
}

function navLabel(code: number | null | undefined): string {
  if (code == null) return 'Unknown'
  return NAV_LABELS[code] ?? `Status ${code}`
}

function isAnchored(v: Vessel): boolean {
  return v.nav_status === 1 || v.nav_status === 5 || (v.sog != null && v.sog < 0.3)
}

function Row({ label, value }: { label: string; value: string | number | null | undefined }) {
  if (value === null || value === undefined || value === '') return null
  return (
    <div className="flex items-baseline justify-between gap-3 py-0.5">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="text-right text-xs font-mono">{value}</span>
    </div>
  )
}

function Section({ children }: { children: React.ReactNode }) {
  return <div className="border-t border-border/60 px-3 py-2 space-y-0.5">{children}</div>
}

function MouBadge({ label, value }: { label: string; value?: string }) {
  if (!value) return null
  const color =
    value === 'White'
      ? 'text-emerald-400'
      : value === 'Grey'
        ? 'text-yellow-400'
        : 'text-red-400'
  return (
    <span className="text-[10px]">
      <span className="text-muted-foreground">{label} </span>
      <span className={color}>{value}</span>
    </span>
  )
}

function riskScoreColor(score: number) {
  if (score >= 50) return 'text-red-400'
  if (score >= 25) return 'text-yellow-400'
  return 'text-emerald-400'
}

function VoyageEventRow({ ev }: { ev: VoyageEvent }) {
  const time = formatUtc(ev.ts)

  if (ev.type === 'port_call') {
    return (
      <div className="flex items-start gap-2 text-[10px]">
        <Anchor size={9} className="mt-0.5 shrink-0 text-muted-foreground/70" />
        <div className="min-w-0">
          <span className="font-medium">{ev.zone ?? 'Anchorage'}</span>
          {ev.dwell_hours != null && (
            <span className="text-muted-foreground ml-1">{ev.dwell_hours.toFixed(0)}h</span>
          )}
          <div className="text-muted-foreground/60">{time}</div>
        </div>
      </div>
    )
  }

  if (ev.type === 'transit') {
    return (
      <div className="flex items-start gap-2 text-[10px]">
        <Navigation size={9} className="mt-0.5 shrink-0 text-primary/70" />
        <div className="min-w-0">
          <span className="font-medium">{ev.zone ?? 'Transit'}</span>
          {ev.direction && <span className="text-muted-foreground ml-1">{ev.direction}</span>}
          {ev.laden != null && (
            <span className={`ml-1.5 rounded px-1 py-px text-[9px] ${ev.laden ? 'bg-blue-500/20 text-blue-300' : 'bg-muted text-muted-foreground'}`}>
              {ev.laden ? 'laden' : 'ballast'}
            </span>
          )}
          <div className="text-muted-foreground/60">{time}</div>
        </div>
      </div>
    )
  }

  if (ev.type === 'reroute') {
    return (
      <div className="flex items-start gap-2 text-[10px]">
        <ArrowLeftRight size={9} className="mt-0.5 shrink-0 text-yellow-400/80" />
        <div className="min-w-0 truncate">
          <span className="text-muted-foreground line-through truncate">{ev.old_destination ?? '?'}</span>
          <span className="mx-1 text-muted-foreground/60">-&gt;</span>
          <span className="font-medium">{ev.new_destination ?? '?'}</span>
          <div className="text-muted-foreground/60">{time}</div>
        </div>
      </div>
    )
  }

  if (ev.type === 'cargo_load') {
    return (
      <div className="flex items-start gap-2 text-[10px]">
        <TrendingUp size={9} className="mt-0.5 shrink-0 text-green-400" />
        <div className="min-w-0">
          <span className="font-medium text-green-400">Loading</span>
          {ev.change_m != null && (
            <span className="text-muted-foreground ml-1">
              {ev.draught_before?.toFixed(1)}m -&gt; {ev.draught_after?.toFixed(1)}m (+{ev.change_m.toFixed(1)}m)
            </span>
          )}
          <div className="text-muted-foreground/60">{time}</div>
        </div>
      </div>
    )
  }

  if (ev.type === 'cargo_discharge') {
    return (
      <div className="flex items-start gap-2 text-[10px]">
        <TrendingDown size={9} className="mt-0.5 shrink-0 text-orange-400" />
        <div className="min-w-0">
          <span className="font-medium text-orange-400">Discharging</span>
          {ev.change_m != null && (
            <span className="text-muted-foreground ml-1">
              {ev.draught_before?.toFixed(1)}m -&gt; {ev.draught_after?.toFixed(1)}m (-{ev.change_m.toFixed(1)}m)
            </span>
          )}
          <div className="text-muted-foreground/60">{time}</div>
        </div>
      </div>
    )
  }

  if (ev.type === 'sts') {
    return (
      <div className="flex items-start gap-2 text-[10px]">
        <Ship size={9} className="mt-0.5 shrink-0 text-purple-400/80" />
        <div className="min-w-0 truncate">
          <span className="font-medium">STS Transfer</span>
          {ev.name2 && <span className="text-muted-foreground ml-1">w/ {ev.name2}</span>}
          <div className="text-muted-foreground/60">{time}</div>
        </div>
      </div>
    )
  }

  return null
}

/** MarineTraffic-inspired vessel detail panel. */
export function VesselDetail({
  vessel,
  trailHours,
  onTrailHoursChange,
  onClose,
}: {
  vessel: Vessel
  trailHours: 24 | 168
  onTrailHoursChange: (h: 24 | 168) => void
  onClose: () => void
}) {
  const color = colorFor(vessel.kind, vessel.segment)
  const anchored = isAnchored(vessel)
  const { data: eq, isLoading: eqLoading } = useEquasis(vessel.imo)
  const { data: vesselState } = useVesselState(vessel.mmsi)
  const { data: voyages } = useVoyages(vessel.mmsi, 14)
  const { data: behavioralRisk } = useVesselBehavioralRisk(vessel.mmsi)
  const { data: etaData } = useVesselEta(vessel.mmsi)
  const etaPreds = etaData?.predictions ?? []
  const { data: destData } = useVesselDestination(vessel.mmsi)
  const destCandidates = destData?.candidates ?? []

  return (
    <div className="flex min-h-0 w-full flex-col md:w-64">
      {/* Header - always visible */}
      <div className="flex items-start gap-2 px-3 pt-3 pb-2 shrink-0">
        <span
          className="mt-0.5 h-3 w-3 shrink-0 rounded-sm"
          style={{ background: color }}
        />
        <div className="min-w-0 flex-1">
          <div className="truncate font-semibold leading-tight text-sm">
            {vessel.name ?? `MMSI ${vessel.mmsi}`}
          </div>
          <div className="flex items-center gap-1.5 mt-0.5">
            {anchored ? (
              <Anchor size={10} className="text-muted-foreground" />
            ) : (
              <Navigation size={10} className="text-muted-foreground" />
            )}
            <span className="text-xs text-muted-foreground">{navLabel(vessel.nav_status)}</span>
            {vessel.stale && (
              <span className="rounded bg-zinc-700/60 px-1.5 py-px text-[9px] font-medium text-zinc-400">
                dark {vessel.age_minutes != null && vessel.age_minutes >= 60
                  ? `${Math.round(vessel.age_minutes / 60)}h`
                  : `${vessel.age_minutes}m`} ago
              </span>
            )}
          </div>
        </div>
        <button onClick={onClose} className="shrink-0 text-muted-foreground hover:text-foreground" aria-label="Close">
          <X size={15} />
        </button>
      </div>

      {/* Scrollable body */}
      <div className="min-h-0 overflow-y-auto">
      {/* Type + segment */}
      <div className="flex gap-2 px-3 pb-2">
        <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] uppercase tracking-wide">
          {vessel.segment ?? 'Unknown'}
        </span>
        <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-muted-foreground">
          {vessel.kind}
        </span>
      </div>

      {/* Motion */}
      <Section>
        <div className="text-[11px] font-semibold text-muted-foreground mb-1 flex items-center gap-2">
          <span>Motion</span>
          {vesselState?.laden && (
            <span className={`rounded px-1.5 py-px text-[9px] font-medium uppercase tracking-wide ${
              vesselState.laden === 'laden' ? 'bg-blue-500/20 text-blue-300' :
              vesselState.laden === 'ballast' ? 'bg-muted text-muted-foreground' :
              'bg-muted text-muted-foreground'
            }`}>
              {vesselState.laden}
            </span>
          )}
          {vesselState?.days_at_anchor != null && vesselState.days_at_anchor > 0 && (
            <span className="ml-auto rounded px-1.5 py-px text-[9px] font-medium bg-amber-500/15 text-amber-400">
              {vesselState.days_at_anchor < 1
                ? `${Math.round(vesselState.days_at_anchor * 24)}h at anchor`
                : `${vesselState.days_at_anchor}d at anchor`}
            </span>
          )}
        </div>
        <Row label="Speed" value={vessel.sog != null ? `${vessel.sog.toFixed(1)} kn` : null} />
        <Row label="Course" value={vessel.cog != null ? `${Math.round(vessel.cog)}°` : null} />
        <Row label="Heading" value={vessel.heading != null ? `${Math.round(vessel.heading)}°` : null} />
        {vessel.sog != null && vessel.sog > 0.3 && (
          <div className="mt-1.5 h-1 w-full rounded-full bg-muted overflow-hidden">
            <div
              className="h-full rounded-full transition-all"
              style={{ width: `${Math.min(100, (vessel.sog / 20) * 100)}%`, background: color }}
            />
          </div>
        )}
      </Section>

      {/* Voyage */}
      <Section>
        <div className="text-[11px] font-semibold text-muted-foreground mb-1">Voyage</div>
        {vessel.origin && <Row label="Origin" value={vessel.origin} />}
        <Row label="Destination" value={vessel.destination} />
        <Row label="ETA (reported)" value={vessel.eta ? formatAisEta(vessel.eta) : null} />
        {etaPreds.length > 0 && (() => {
          // Compute remaining hours from absolute arrival timestamp so the display
          // stays correct even when predictions are several hours old.
          const nowMs = Date.now()
          const live = etaPreds
            .map(pred => {
              // parseUtc: the stamp is naive UTC; `new Date()` would read it in the viewer's zone
              const arrivalMs = parseUtc(pred.eta_arrival_ts)?.getTime() ?? null
              const remainingH = arrivalMs != null ? (arrivalMs - nowMs) / 3_600_000 : pred.eta_p50_h
              // Offset band endpoints by same staleness delta
              const deltaH = pred.eta_p50_h != null && remainingH != null
                ? remainingH - pred.eta_p50_h
                : 0
              return { pred, remainingH, deltaH }
            })
            .filter(({ remainingH }) => remainingH == null || remainingH > 0) // past its P50 on the clock: nothing useful to show
          if (!live.length) return null
          // The resolved AIS destination (if any) is shown first and prominently -
          // it answers "when does it reach where it says it's going"; the geometric
          // targets ahead (chokepoints/ports on its track) follow as waypoints.
          const dest = live.filter(({ pred }) => pred.target_type === 'destination')
          const waypoints = live.filter(({ pred }) => pred.target_type !== 'destination')
          const renderRow = ({ pred, remainingH, deltaH }: typeof live[number], lead: React.ReactNode, band: boolean) => (
            <div key={pred.target_id} className="flex items-baseline justify-between gap-2 py-0.5">
              <span className="text-xs text-muted-foreground truncate min-w-0">
                {lead}{' '}
                <span className="text-muted-foreground/60 text-[10px]">
                  to {pred.target_name ?? pred.target_id}
                  {pred.p_arrive != null && (
                    <span
                      className="ml-1 text-foreground/70"
                      title="Chance that our AIS sees the ship arrive there, stated when the ETA was computed"
                    >
                      {formatChance(pred.p_arrive)}
                    </span>
                  )}
                  {pred.target_observed === false && (
                    <span
                      className="ml-1 text-amber-300"
                      title="Outside our AIS coverage: no arrival has been observed at this target, so this ETA cannot be scored."
                    >
                      not validated
                    </span>
                  )}
                </span>
              </span>
              <EtaChip
                vessel={{
                  eta_true_h: remainingH,
                  eta_low_h: pred.eta_low_h != null ? Math.max(0, pred.eta_low_h + deltaH) : null,
                  eta_high_h: pred.eta_high_h != null ? pred.eta_high_h + deltaH : null,
                  eta_naive_h: pred.eta_naive_h,
                  eta_method: pred.method,
                }}
                fallbackH={pred.eta_naive_h}
                showBand={band}
              />
            </div>
          )
          return (
            <div className="mt-0.5 space-y-0.5">
              {dest.map(l => renderRow(l, <span className="font-medium text-foreground/80">Destination</span>, true))}
              {waypoints.map((l, i) =>
                renderRow(l, i === 0 ? (dest.length ? 'Waypoints' : 'True ETA') : '', dest.length === 0 && i === 0),
              )}
              <Link to="/eta" className="inline-block pt-0.5 text-[10px] text-muted-foreground/70 hover:text-primary hover:underline">
                How these ETAs score
              </Link>
            </div>
          )
        })()}
        <Row label="Draught" value={vessel.draught != null ? `${vessel.draught.toFixed(1)} m` : null} />
      </Section>

      {/* Predicted destination - where the model thinks it's actually going,
          contrasted against the free-text AIS destination the crew reported */}
      {destCandidates.length > 0 && (
        <Section>
          <div className="text-[11px] font-semibold text-muted-foreground mb-1 flex items-center gap-1.5">
            <span>Predicted destination</span>
            {destData?.disagrees_with_reported && (
              <span className="ml-auto flex items-center gap-1 rounded bg-amber-500/15 px-1.5 py-px text-[9px] font-medium text-amber-400">
                <ArrowLeftRight size={9} />
                reroute?
              </span>
            )}
          </div>
          <div className="space-y-1">
            {destCandidates.map(c => (
              <div key={c.target_id} className="space-y-0.5">
                <div className="flex items-baseline justify-between gap-2">
                  <span className="text-xs truncate min-w-0">
                    {c.target_name ?? c.target_id}
                    {c.reported_match && (
                      <span className="ml-1 text-[9px] text-muted-foreground/70">(reported)</span>
                    )}
                  </span>
                  <span className="text-xs font-mono tabular-nums text-muted-foreground shrink-0">
                    {c.prob != null ? `${Math.round(c.prob * 100)}%` : '—'}
                  </span>
                </div>
                <div className="h-1 w-full rounded-full bg-muted overflow-hidden">
                  <div
                    className="h-full rounded-full bg-primary/70"
                    style={{ width: `${Math.min(100, (c.prob ?? 0) * 100)}%` }}
                  />
                </div>
              </div>
            ))}
          </div>
          <div className="mt-1 text-[9px] text-muted-foreground/60">
            {destData?.candidates[0]?.method === 'ml' ? 'ML model' : 'Heuristic model'}
          </div>
        </Section>
      )}

      {/* Voyage history (port calls, transits, reroutes) */}
      {voyages && voyages.events.length > 0 && (
        <Section>
          <div className="text-[11px] font-semibold text-muted-foreground mb-1.5">History (14d)</div>
          <div className="space-y-1">
            {voyages.events.slice(-8).map((ev, i) => (
              <VoyageEventRow key={i} ev={ev} />
            ))}
          </div>
        </Section>
      )}

      {/* Behavioral risk */}
      {behavioralRisk && (behavioralRisk.total_score > 0 || behavioralRisk.sts_count > 0 || behavioralRisk.reroute_count > 0) && (
        <Section>
          <div className="text-[11px] font-semibold text-muted-foreground mb-1 flex items-center gap-1.5">
            <AlertTriangle size={9} className={
              behavioralRisk.risk_level === 'Critical' ? 'text-red-400' :
              behavioralRisk.risk_level === 'High' ? 'text-orange-400' :
              behavioralRisk.risk_level === 'Elevated' ? 'text-yellow-400' :
              'text-muted-foreground'
            } />
            <span>Behavioral Risk</span>
            <span className={`ml-auto text-[9px] font-semibold rounded px-1 py-px ${
              behavioralRisk.risk_level === 'Critical' ? 'bg-red-500/20 text-red-400' :
              behavioralRisk.risk_level === 'High' ? 'bg-orange-500/20 text-orange-400' :
              behavioralRisk.risk_level === 'Elevated' ? 'bg-yellow-500/20 text-yellow-400' :
              'bg-muted text-muted-foreground'
            }`}>
              {behavioralRisk.risk_level}
            </span>
          </div>
          <div className="flex items-center gap-1.5 mb-1.5">
            <div className="h-1 flex-1 rounded-full bg-muted/60 overflow-hidden">
              <div
                className={`h-full rounded-full ${
                  behavioralRisk.total_score >= 75 ? 'bg-red-500' :
                  behavioralRisk.total_score >= 50 ? 'bg-orange-500' :
                  behavioralRisk.total_score >= 25 ? 'bg-yellow-500' :
                  'bg-green-500/60'
                }`}
                style={{ width: `${behavioralRisk.total_score}%` }}
              />
            </div>
            <span className="text-[10px] font-mono tabular-nums text-muted-foreground w-7 text-right">
              {behavioralRisk.total_score}/100
            </span>
          </div>
          <div className="flex gap-3 text-[10px]">
            <span className="text-muted-foreground">
              STS <span className={behavioralRisk.sts_count > 0 ? 'text-orange-400 font-medium' : ''}>{behavioralRisk.sts_count}</span>
            </span>
            <span className="text-muted-foreground">
              Reroutes <span className={behavioralRisk.reroute_count > 0 ? 'text-yellow-400 font-medium' : ''}>{behavioralRisk.reroute_count}</span>
            </span>
            <span className="text-muted-foreground">{behavioralRisk.days}d window</span>
          </div>
        </Section>
      )}

      {/* Identity */}
      <Section>
        <div className="text-[11px] font-semibold text-muted-foreground mb-1">Identity</div>
        <Row label="MMSI" value={vessel.mmsi} />
        {vessel.imo != null && <Row label="IMO" value={vessel.imo} />}
        {vessel.flag && (
          <div className="flex items-baseline justify-between gap-3 py-0.5">
            <span className="text-xs text-muted-foreground">Flag</span>
            <span className="flex items-center gap-1.5 text-right text-xs font-mono">
              {vessel.flag}
              {vessel.flag_code && <span className="text-muted-foreground/60">{vessel.flag_code}</span>}
              {vessel.flag_foc && <span className="rounded bg-amber-500/20 px-1 py-px text-[9px] font-bold uppercase text-amber-400">FOC</span>}
              {vessel.flag_shadow && <span className="rounded bg-red-500/20 px-1 py-px text-[9px] font-bold uppercase text-red-400">shadow</span>}
            </span>
          </div>
        )}
        <Row label="Region" value={regionLabel(vessel.region)} />
        <Row label="Position" value={`${vessel.lat.toFixed(3)}, ${vessel.lon.toFixed(3)}`} />
        <Row label="Last seen" value={formatUtc(vessel.updated_ts)} />
      </Section>

      {/* Equasis registry data (only shown when IMO present) */}
      {vessel.imo != null && (
        <Section>
          <div className="text-[11px] font-semibold text-muted-foreground mb-1">
            Registry (Equasis)
          </div>
          {eqLoading && (
            <div className="text-[10px] text-muted-foreground">Loading...</div>
          )}
          {eq && (
            <>
              <Row label="Owner" value={eq.owner} />
              <Row label="ISM Manager" value={eq.ism_manager} />
              <Row label="Class" value={eq.class_society} />
              <Row label="P&I" value={eq.pi_club} />
              <Row label="Flag" value={eq.flag} />
              <Row label="Type" value={eq.ship_type} />
              <Row label="Built" value={eq.year_built} />
              <Row label="GT" value={eq.gross_tonnage} />
              <Row label="DWT" value={eq.dwt} />
              {eq.detention_rate_pct != null && (
                <div className="flex items-baseline justify-between gap-3 py-0.5">
                  <span className="text-xs text-muted-foreground">Detention</span>
                  <span
                    className={`text-right text-xs font-mono ${
                      eq.detention_rate_pct >= 10
                        ? 'text-red-400'
                        : eq.detention_rate_pct >= 5
                          ? 'text-yellow-400'
                          : 'text-emerald-400'
                    }`}
                  >
                    {eq.detention_rate_pct}%
                  </span>
                </div>
              )}
              {(eq.paris_mou || eq.tokyo_mou) && (
                <div className="flex gap-3 py-0.5">
                  <MouBadge label="Paris" value={eq.paris_mou} />
                  <MouBadge label="Tokyo" value={eq.tokyo_mou} />
                </div>
              )}
              {eq.ofac_sanctioned && (
                <div className="mt-1 rounded border border-red-500/50 bg-red-500/15 px-2 py-1 text-[10px] font-semibold text-red-300 uppercase tracking-wide">
                  OFAC SDN Sanctioned
                </div>
              )}
              {eq.risk_score != null && (
                <>
                  <div className="flex items-baseline justify-between gap-3 pt-1.5 pb-0.5">
                    <span className="text-xs text-muted-foreground">Risk score</span>
                    <span className={`text-xs font-mono font-semibold ${riskScoreColor(eq.risk_score)}`}>
                      {eq.risk_score}/100
                    </span>
                  </div>
                  {eq.risk_indicators && eq.risk_indicators.length > 0 && (
                    <div className="mt-0.5 space-y-0.5">
                      {eq.risk_indicators.map((ind, i) => (
                        <div key={i} className="text-[10px] text-muted-foreground pl-2 leading-tight">
                          <span className="mr-1 text-muted-foreground/60">+</span>{ind}
                        </div>
                      ))}
                    </div>
                  )}
                </>
              )}
            </>
          )}
        </Section>
      )}

      </div>{/* end scrollable body */}

      {/* External links - pinned footer */}
      <div className="flex gap-2 border-t border-border/60 px-3 py-2 shrink-0">
        <a
          href={`https://www.marinetraffic.com/en/ais/details/ships/mmsi:${vessel.mmsi}`}
          target="_blank"
          rel="noopener noreferrer"
          className="text-[10px] text-primary hover:underline"
        >
          MarineTraffic
        </a>
        <a
          href={`https://www.vesselfinder.com/?mmsi=${vessel.mmsi}`}
          target="_blank"
          rel="noopener noreferrer"
          className="text-[10px] text-primary hover:underline"
        >
          VesselFinder
        </a>
      </div>

      {/* Trail window toggle - pinned footer */}
      <div className="flex items-center gap-2 border-t border-border/60 px-3 py-2 shrink-0">
        <span className="text-[11px] font-semibold text-muted-foreground">Trail</span>
        <div className="flex gap-1 ml-auto">
          {([24, 168] as const).map((h) => (
            <button
              key={h}
              onClick={() => onTrailHoursChange(h)}
              className={`rounded px-2 py-0.5 text-[10px] font-medium transition-colors ${
                trailHours === h
                  ? 'bg-primary/20 text-primary'
                  : 'text-muted-foreground hover:text-foreground'
              }`}
            >
              {h === 24 ? '24h' : '7d'}
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}
