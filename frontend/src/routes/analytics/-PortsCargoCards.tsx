// Ports & Cargo tab: composes the card modules in display order.
import {
  PortArrivalForecastCard, PortFlowCard, ActualArrivalsCard, PortCongestionCard,
  ChokepointCongestionCard, AnchorageOccupancyCard, DensityCard,
} from './-PortsCards'
import {
  TradeLaneMatrixCard, DestinationFlowCard, CargoTransitionsCard, CargoStateChangesCard, LadenCard,
} from './-CargoCards'
import { EuropeanInboundCard, LngIntelligenceCard } from './-EuropeanSupplyCards'
import { Link } from '@tanstack/react-router'

// ---------------------------------------------------------------------------
// Default export: Ports & Cargo tab component
// ---------------------------------------------------------------------------
export default function PortsCargoTab() {
  return (
    <div className="space-y-6">
      <LngIntelligenceCard />
      <EuropeanInboundCard />
      <p className="rounded-md border border-border bg-card px-4 py-3 text-xs text-muted-foreground">
        ETA accuracy, the live ledger score and the out-of-time validation moved to{' '}
        <Link to="/eta" className="font-medium text-primary hover:underline">
          the ETA page
        </Link>
        .
      </p>
      <PortArrivalForecastCard />
      <PortFlowCard />
      <ActualArrivalsCard />
      <PortCongestionCard />
      <ChokepointCongestionCard />
      <AnchorageOccupancyCard />
      <TradeLaneMatrixCard />
      <DestinationFlowCard />
      <CargoStateChangesCard />
      <CargoTransitionsCard />
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <LadenCard />
        <DensityCard />
      </div>
    </div>
  )
}
