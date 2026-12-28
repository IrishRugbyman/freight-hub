import { useEffect } from 'react'
import { Loader2, Pause, Play, X } from 'lucide-react'
import { Panel } from '@/components/ui/panel'
import { formatUtc } from '@/lib/time'

const FRAME_MS = 125

/** Player for the last 24 h: play, scrub, leave. */
export function ReplayBar({
  frames,
  frame,
  playing,
  loading,
  failed,
  onFrame,
  onPlaying,
  onClose,
}: {
  frames: string[]
  frame: number
  playing: boolean
  loading: boolean
  failed: boolean
  onFrame: (f: number) => void
  onPlaying: (p: boolean) => void
  onClose: () => void
}) {
  const last = frames.length - 1

  useEffect(() => {
    if (!playing || last < 1) return
    if (frame >= last) {
      onPlaying(false)
      return
    }
    const t = setTimeout(() => onFrame(frame + 1), FRAME_MS)
    return () => clearTimeout(t)
  }, [playing, frame, last, onFrame, onPlaying])

  function toggle() {
    if (!playing && frame >= last) onFrame(0)
    onPlaying(!playing)
  }

  return (
    <Panel className="flex w-full items-center gap-3 px-3 py-2 text-xs">
      {loading ? (
        <span className="flex flex-1 items-center gap-1.5 text-muted-foreground">
          <Loader2 size={12} className="animate-spin" /> Loading the last 24 h...
        </span>
      ) : failed || last < 1 ? (
        <span className="flex-1 text-muted-foreground">
          {failed ? 'Replay unavailable, try again later' : 'No stored positions match'}
        </span>
      ) : (
        <>
          <button
            type="button"
            onClick={toggle}
            aria-label={playing ? 'Pause replay' : 'Play replay'}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground hover:opacity-90"
          >
            {playing ? <Pause size={14} /> : <Play size={14} />}
          </button>
          <input
            type="range"
            min={0}
            max={last}
            value={Math.min(frame, last)}
            onChange={(e) => {
              onPlaying(false)
              onFrame(Number(e.target.value))
            }}
            aria-label="Replay time"
            aria-valuetext={formatUtc(frames[Math.min(frame, last)])}
            className="min-w-0 flex-1 accent-primary"
          />
          <span className="shrink-0 whitespace-nowrap text-right font-mono tabular-nums">
            {formatUtc(frames[Math.min(frame, last)])}
          </span>
        </>
      )}
      <button
        type="button"
        onClick={onClose}
        aria-label="Back to live"
        title="Back to live"
        className="-mr-1 shrink-0 p-1.5 text-muted-foreground hover:text-foreground"
      >
        <X size={14} />
      </button>
    </Panel>
  )
}
