import { describe, expect, it } from 'vitest'
import {
  chanceClass,
  differenceVerdict,
  etaMethodLabel,
  etaTargetLabel,
  formatChance,
  formatMedianCi,
  formatSigned,
  gateCase,
  gateEvidence,
  ledgerState,
  minChance,
  ootRow,
  parseEtaSearch,
} from './etaPage'
import type { EtaGateCase, EtaGateResponse, EtaLedgerResponse, EtaOotComparison, EtaOotResponse, EtaOotRow } from './api'

describe('etaTargetLabel', () => {
  it('keeps a curated port name', () => {
    expect(etaTargetLabel('port:rotterdam', 'Rotterdam')).toBe('Rotterdam')
    expect(etaTargetLabel('port:mugardos_ferrol', 'Mugardos / Ferrol')).toBe('Mugardos / Ferrol')
  })
  it('turns a raw id tail into the region name', () => {
    expect(etaTargetLabel('cp:hormuz', 'hormuz')).toBe('Strait of Hormuz')
    expect(etaTargetLabel('cp:suez', 'suez')).toBe('Suez Canal')
  })
  it('title-cases a zone the region map does not know', () => {
    expect(etaTargetLabel('zone:arab_gulf_north', 'arab_gulf_north')).toBe('Arab Gulf North')
  })
  it('falls back to the id tail when the name is missing', () => {
    expect(etaTargetLabel('zone:busan', null)).toBe('Busan')
  })
})

describe('parseEtaSearch', () => {
  it('keeps the filters a shared link carries, whatever type the router read', () => {
    expect(parseEtaSearch({ to: 'port', model: 'ml', chance: 0.1 })).toEqual({ to: 'port', model: 'ml', chance: '0.1' })
    expect(parseEtaSearch({ chance: 'any' }).chance).toBe('any')
  })
  it('drops what it does not know', () => {
    expect(parseEtaSearch({ to: 'moon', model: 7, chance: '0.9', x: 1 })).toEqual({})
  })
  it('opens on likely arrivals', () => {
    expect(minChance(parseEtaSearch({}).chance)).toBe('0.5')
    expect(minChance('0.1')).toBe('0.1')
    expect(minChance('any')).toBe('0')
  })
})

describe('formatChance', () => {
  it('never claims certainty either way', () => {
    expect(formatChance(0)).toBe('<1%')
    expect(formatChance(0.0099)).toBe('<1%')
    expect(formatChance(0.01)).toBe('1%')
    expect(formatChance(0.9)).toBe('90%')
    expect(formatChance(0.97)).toBe('>90%')
  })
  it('shows a dash where an arrival could not be seen, unlike a low chance', () => {
    expect(formatChance(null)).toBe('-')
    expect(formatChance(undefined)).toBe('-')
    expect(chanceClass(null)).not.toBe(chanceClass(0.02))
  })
})

describe('etaMethodLabel', () => {
  it('names the serving model', () => {
    expect(etaMethodLabel('ml')).toBe('ML')
    expect(etaMethodLabel('physics')).toBe('Physics')
    expect(etaMethodLabel('x')).toBe('x')
  })
})

const ledger = (over: Partial<EtaLedgerResponse>): EtaLedgerResponse => ({
  available: true, as_of: '', started_at: null, n_issued: 0, n_pending: 0, n_arrived: 0,
  n_expired: 0, n_excluded: 0, signal_rule_from: null, nominal_coverage: 0.8, min_n: 30, overall: null, by_lead: [],
  by_target_type: [], by_model: [], by_call_kind: [], ...over,
})

describe('ledgerState', () => {
  it('walks the ledger life cycle', () => {
    expect(ledgerState(undefined)).toBe('unavailable')
    expect(ledgerState(ledger({ available: false }))).toBe('unavailable')
    expect(ledgerState(ledger({}))).toBe('empty')
    expect(ledgerState(ledger({ n_issued: 10, n_pending: 10 }))).toBe('pending')
    expect(ledgerState(ledger({ n_issued: 10, n_arrived: 1 }))).toBe('scoring')
  })
})

const row = (over: Partial<EtaOotRow>): EtaOotRow => ({
  model: 'served', lead_basis: 'actual', lead_bucket: '24-48h', target_type: 'all', n: 10,
  n_voyages: 5, published: true, med_abs_err_h: 12.04, bias_h: -3, p90_abs_err_h: 20,
  interval_coverage: 0.8, med_ci_lo: 11.5, med_ci_hi: 12.6, ...over,
})

describe('formatMedianCi', () => {
  it('shows the median and its interval', () => {
    expect(formatMedianCi(row({}))).toBe('12.0h (11.5-12.6)')
  })
  it('shows only the median when there is no interval', () => {
    expect(formatMedianCi(row({ med_ci_lo: null, med_ci_hi: null }))).toBe('12.0h')
  })
  it('shows a dash for a withheld or missing row, never a number', () => {
    expect(formatMedianCi(row({ published: false, med_abs_err_h: null }))).toBe('-')
    expect(formatMedianCi(undefined)).toBe('-')
  })
})

describe('differenceVerdict', () => {
  const cmp = (lo: number | null, hi: number | null): EtaOotComparison => ({
    lead_bucket: 'all', target_type: 'all', model: 'served', baseline: 'naive', n: 1,
    n_voyages: 1, delta_med_abs_err_h: 0, ci_lo: lo, ci_hi: hi,
  })
  it('calls it only when the interval excludes zero', () => {
    expect(differenceVerdict(cmp(-5, -2))).toBe('better')
    expect(differenceVerdict(cmp(1, 3))).toBe('worse')
    expect(differenceVerdict(cmp(-1, 2))).toBe('tie')
    expect(differenceVerdict(cmp(null, null))).toBeNull()
    expect(differenceVerdict(undefined)).toBeNull()
  })
})

describe('ootRow', () => {
  const oot = {
    rows: [
      row({}),
      row({ lead_basis: 'predicted', med_abs_err_h: 99 }),
      row({ lead_basis: 'all', lead_bucket: 'all', med_abs_err_h: 5 }),
    ],
  } as unknown as EtaOotResponse
  it('picks the actual-lead row by default and the unconditional row for "all"', () => {
    expect(ootRow(oot, 'served', '24-48h', 'all')?.med_abs_err_h).toBe(12.04)
    expect(ootRow(oot, 'served', '24-48h', 'all', 'predicted')?.med_abs_err_h).toBe(99)
    expect(ootRow(oot, 'served', 'all', 'all')?.med_abs_err_h).toBe(5)
    expect(ootRow(oot, 'naive', '24-48h', 'all')).toBeUndefined()
  })
})

describe('formatSigned', () => {
  it('always shows the sign', () => {
    expect(formatSigned(-17.14)).toBe('-17.1h')
    expect(formatSigned(0.4)).toBe('+0.4h')
    expect(formatSigned(null)).toBe('-')
  })
})

describe('formatSigned', () => {
  it('has no minus sign on a figure that rounds to zero', () => {
    expect(formatSigned(-0.04)).toBe('0.0h')
    expect(formatSigned(-0.06)).toBe('-0.1h')
  })
})

describe('the gate', () => {
  const tested = {
    call_kind: 'candidate', lead: '6-12h', served: 'model', n: 233, mean_diff_h: -3.119, ci_lo: -4.49, ci_hi: -1.79,
  } as EtaGateCase
  const thin = { call_kind: 'candidate', lead: '24-48h', served: 'naive', n: 18, mean_diff_h: null } as EtaGateCase

  it('finds a case by kind and lead', () => {
    const gate = { cases: [tested, thin] } as EtaGateResponse
    expect(gateCase(gate, 'candidate', '24-48h')).toBe(thin)
    expect(gateCase(gate, 'passage', '24-48h')).toBeUndefined()
    expect(gateCase(undefined, 'passage', '24-48h')).toBeUndefined()
  })
  it('says what the comparison found, or why there is none', () => {
    expect(gateEvidence(tested)).toBe('-3.1h (-4.5 to -1.8), 233 arrivals')
    expect(gateEvidence(thin)).toBe('18 arrivals, too few to test')
    expect(gateEvidence(undefined)).toBe('no arrivals yet')
  })
})
