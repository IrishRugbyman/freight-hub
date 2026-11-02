/** Tailwind's `md` breakpoint in px; panels that start open on desktop start collapsed below it. */
export const MD_BREAKPOINT_PX = 768

/** True when the viewport is at least the `md` breakpoint (read once; defaults to true without a window). */
export function isDesktopViewport(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return true
  return window.matchMedia(`(min-width: ${MD_BREAKPOINT_PX}px)`).matches
}
