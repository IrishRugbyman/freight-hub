import { createFileRoute } from '@tanstack/react-router'
import { EtaAccuracyCard, EtaByTargetCard } from './eta/-InSampleCards'
import { ArrivalChanceCard } from './eta/-ArrivalChance'
import { GateCard } from './eta/-Gate'
import { LedgerScoreCard } from './eta/-LedgerScore'
import { LiveEtasCard } from './eta/-LiveEtas'
import { OutOfTimeCard } from './eta/-OutOfTime'
import { parseEtaSearch } from '@/lib/etaPage'

export const Route = createFileRoute('/eta')({ component: EtaPage, validateSearch: parseEtaSearch })

const SECTIONS = [
  ['live', 'Live predictions'],
  ['chance', 'Is it going there'],
  ['gate', 'What is served, and why'],
  ['score', 'Live score'],
  ['oot', 'Out of time'],
  ['in-sample', 'In-sample scoreboard'],
] as const

function EtaPage() {
  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-6xl space-y-6 px-4 py-6">
        <header className="space-y-2">
          <h1 className="text-xl font-semibold tracking-tight">True ETA</h1>
          <p className="max-w-3xl text-sm text-muted-foreground">
            Arrival times for tankers and bulk carriers at chokepoints and ports, from real AIS. A
            gradient-boosted model is served only where it beat distance over speed on live calls;
            everywhere else the simple estimate is what you see. The sections below go from what is
            predicted now, to why, to how it is scoring, to the tests behind it.
          </p>
          <nav aria-label="On this page" className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
            {SECTIONS.map(([id, label]) => (
              <a key={id} href={`#${id}`} className="text-muted-foreground hover:text-primary hover:underline">
                {label}
              </a>
            ))}
          </nav>
        </header>
        <section id="live" className="scroll-mt-4">
          <LiveEtasCard />
        </section>
        <section id="chance" className="scroll-mt-4">
          <ArrivalChanceCard />
        </section>
        <section id="gate" className="scroll-mt-4">
          <GateCard />
        </section>
        <section id="score" className="scroll-mt-4">
          <LedgerScoreCard />
        </section>
        <section id="oot" className="scroll-mt-4">
          <OutOfTimeCard />
        </section>
        <section id="in-sample" className="scroll-mt-4 space-y-6">
          <EtaAccuracyCard />
          <EtaByTargetCard />
        </section>
      </div>
    </div>
  )
}
