// True ETA presentation logic (pure, no React, unit-tested).
//
// The backend serves one estimate per call: distance / speed, or the model where it beat
// that on live calls, with an 80% interval taken from recent arrivals. This module turns
// those raw fields into the strings + flags the EtaChip renders, and owns the urgency
// color ramp so it is defined once.

/**
 * Lead, by distance / speed, from which no arrival time is shown. Out there every estimate we
 * have is a day or more off in the median, so a time would claim more than we know.
 */
export const VAGUE_FROM_H = 48
export const VAGUE_LABEL = '2+ days'

export function isVagueEta(naiveH: number | null | undefined): boolean {
  return naiveH != null && naiveH >= VAGUE_FROM_H
}

const METHOD_WORDS: Record<string, string> = { ml: 'ML', physics: 'Physics', naive: 'Distance / speed' }

export interface TrueEta {
  eta_true_h: number | null
  eta_low_h: number | null
  eta_high_h: number | null
  eta_naive_h: number | null
  eta_method: string | null
}

/** Format an hour count compactly: minutes < 1h, hours < 2d, else days. */
export function formatEtaHours(h: number | null | undefined): string {
  if (h == null || !Number.isFinite(h)) return '-'
  if (h < 0) return '-'
  if (h < 1) return `${Math.round(h * 60)}m`
  if (h < 48) return `${h.toFixed(1)}h`
  return `${(h / 24).toFixed(1)}d`
}

/** Urgency text class for an ETA in hours (sooner = hotter). */
export function etaUrgencyClass(h: number | null | undefined): string {
  if (h == null || !Number.isFinite(h)) return 'text-muted-foreground'
  if (h <= 6) return 'text-orange-400'
  if (h <= 24) return 'text-yellow-400'
  return 'text-muted-foreground'
}

// Method badge styling, by what served the row.
export const ETA_METHOD_BADGE: Record<string, string> = {
  ml: 'bg-violet-500/20 text-violet-300 border-violet-500/30',
  physics: 'bg-sky-500/20 text-sky-300 border-sky-500/30',
  naive: 'bg-zinc-500/20 text-zinc-400 border-zinc-500/30',
}

export function etaMethodBadgeClass(method: string | null | undefined): string {
  return ETA_METHOD_BADGE[method ?? ''] ?? ETA_METHOD_BADGE.naive
}

export interface EtaDisplay {
  /** Primary value to show (true ETA when present, else naive). */
  primaryH: number | null
  primaryLabel: string
  /** True when a physics/ml estimate with a calibrated band is available. */
  hasTrue: boolean
  bandLabel: string | null // e.g. "8.2-14.1h", null when no band
  method: string | null
  /** Signed true-minus-naive delta in hours (null when not comparable). */
  deltaH: number | null
  /** Hover tooltip explaining the estimate vs the naive baseline. */
  tooltip: string
}

/**
 * Resolve the raw true-ETA fields into everything the chip needs. `fallbackH`
 * is the card's own naive ETA (e.g. `eta_hours`) used when no true estimate
 * resolved, so the chip always renders a value.
 */
export function resolveEta(v: TrueEta, fallbackH: number | null | undefined): EtaDisplay {
  const trueH = v.eta_true_h
  const naiveH = v.eta_naive_h ?? (fallbackH ?? null)
  const hasTrue = trueH != null && Number.isFinite(trueH)
  const primaryH = hasTrue ? trueH : (fallbackH ?? null)

  const vague = isVagueEta(v.eta_naive_h ?? fallbackH)

  let bandLabel: string | null = null
  if (hasTrue && !vague && v.eta_low_h != null && v.eta_high_h != null) {
    bandLabel = `${formatEtaHours(v.eta_low_h)}-${formatEtaHours(v.eta_high_h)}`
  }

  const deltaH = hasTrue && naiveH != null ? (trueH as number) - naiveH : null

  let tooltip: string
  if (vague) {
    tooltip = 'More than two days out: no estimate we have is good enough to give a time'
  } else if (hasTrue) {
    const method = v.eta_method ?? 'physics'
    const parts = [`${METHOD_WORDS[method] ?? method}: ${formatEtaHours(trueH)}`]
    if (bandLabel) parts.push(`(80% of recent arrivals took ${bandLabel})`)
    if (naiveH != null && method !== 'naive') {
      const sign = (deltaH as number) >= 0 ? '+' : ''
      parts.push(`vs distance / speed ${formatEtaHours(naiveH)} (${sign}${(deltaH as number).toFixed(1)}h)`)
    }
    tooltip = parts.join(' ')
  } else {
    tooltip = naiveH != null ? `Distance / speed: ${formatEtaHours(naiveH)}` : 'ETA unavailable'
  }

  return {
    primaryH,
    primaryLabel: vague ? VAGUE_LABEL : formatEtaHours(primaryH),
    hasTrue,
    bandLabel,
    method: hasTrue && !vague ? (v.eta_method ?? 'physics') : null,
    deltaH,
    tooltip,
  }
}
