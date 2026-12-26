import { useEffect, useRef, useState } from 'react'
import { createRootRoute, Link, Outlet, useRouterState } from '@tanstack/react-router'
import { Menu, Ship, X } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useRecentEventCount } from '@/lib/api'
import { FeedBanner } from '@/components/FeedBanner'

function NavItem({ to, children, disabled }: { to?: string; children: React.ReactNode; disabled?: boolean }) {
  if (disabled) {
    return (
      <span className="cursor-not-allowed px-3 py-1.5 text-sm text-muted-foreground/40">
        {children}{' '}
        <span className="rounded bg-muted px-1 py-px text-[9px] font-medium tracking-wide text-muted-foreground/60">
          soon
        </span>
      </span>
    )
  }
  return (
    <Link
      to={to}
      className="rounded px-3 py-1.5 text-sm text-muted-foreground transition-colors hover:text-foreground [&.active]:bg-primary/10 [&.active]:font-medium [&.active]:text-primary"
      activeProps={{ className: 'active' }}
    >
      {children}
    </Link>
  )
}

function NavLinks({ eventCount }: { eventCount: number | undefined }) {
  return (
<>
      <NavItem to="/tracker">Tracker</NavItem>
      <NavItem to="/brief">Brief</NavItem>
      <NavItem to="/eta">ETA</NavItem>
      <NavItem to="/fleet">Fleet</NavItem>
      <NavItem to="/pipelines">Pipelines</NavItem>
      <span className="mx-1.5 hidden h-3.5 w-px bg-border lg:inline-block" />
      <NavItem to="/analytics">Analytics</NavItem>
      <NavItem to="/events">
        <span className="flex items-center gap-1.5">
          Events
          {eventCount != null && eventCount > 0 && (
            <span className="rounded-full bg-primary/20 px-1.5 py-px text-[10px] font-semibold tabular-nums text-primary">
              {eventCount > 99 ? '99+' : eventCount}
            </span>
          )}
        </span>
      </NavItem>
      <NavItem to="/cycle">Cycle</NavItem>
      <span className="mx-1.5 hidden h-3.5 w-px bg-border lg:inline-block" />
      <NavItem to="/routes">Routes</NavItem>
      <NavItem to="/dispersion">Dispersion</NavItem>
    </>
  )
}

function RootLayout() {
  const { data: eventCount } = useRecentEventCount()
  const [menuOpen, setMenuOpen] = useState(false)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const panelRef = useRef<HTMLElement>(null)
  const pathname = useRouterState({ select: (s) => s.location.pathname })

  // Close on navigation (covers back/forward and links that bypass the panel click handler).
  useEffect(() => setMenuOpen(false), [pathname])

  // Focus: first link on open; Escape closes and returns focus to the toggle button.
  useEffect(() => {
    if (!menuOpen) return
    panelRef.current?.querySelector<HTMLElement>('a')?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setMenuOpen(false)
        buttonRef.current?.focus()
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [menuOpen])

  return (
    <div className="flex h-full flex-col">
      <header className={cn('flex items-center gap-5 border-b border-border bg-card/40 px-4 py-2')}>
        <Link to="/" className="flex items-center gap-2 transition-opacity hover:opacity-80">
          <Ship size={16} className="text-primary" strokeWidth={2.5} />
          <span className="text-sm font-semibold tracking-tight">Freight Hub</span>
        </Link>
        <nav aria-label="Main" className="hidden items-center gap-0.5 lg:flex">
          <NavLinks eventCount={eventCount} />
        </nav>
        <Link
          to="/"
          hash="data-sources"
          className="ml-auto hidden text-xs text-muted-foreground/60 transition-colors hover:text-muted-foreground lg:inline"
        >
          data sources
        </Link>
        <a
          href="https://quant.lbzgiu.xyz"
          className="hidden text-xs text-muted-foreground/60 transition-colors hover:text-muted-foreground lg:inline"
        >
          quant portfolio
        </a>
        <button
          ref={buttonRef}
          type="button"
          aria-expanded={menuOpen}
          aria-controls="mobile-nav"
          aria-label={menuOpen ? 'Close menu' : 'Open menu'}
          onClick={() => setMenuOpen((o) => !o)}
          className="ml-auto flex h-9 w-9 items-center justify-center rounded-md border border-border text-muted-foreground hover:text-foreground lg:hidden"
        >
          {menuOpen ? <X size={18} /> : <Menu size={18} />}
        </button>
      </header>
      {menuOpen && (
        <nav
          id="mobile-nav"
          ref={panelRef}
          aria-label="Main"
          className="flex flex-col gap-0.5 border-b border-border bg-card px-3 py-2 lg:hidden [&_a]:py-2.5"
          onClick={(e) => {
            if ((e.target as HTMLElement).closest('a')) setMenuOpen(false)
          }}
        >
          <NavLinks eventCount={eventCount} />
          <Link
            to="/"
            hash="data-sources"
            className="px-3 py-2.5 text-sm text-muted-foreground/60 hover:text-muted-foreground"
          >
            data sources
          </Link>
          <a
            href="https://quant.lbzgiu.xyz"
            className="px-3 py-2.5 text-sm text-muted-foreground/60 hover:text-muted-foreground"
          >
            quant portfolio
          </a>
        </nav>
      )}
      <FeedBanner />
      <main className="min-h-0 flex-1">
        <Outlet />
      </main>
    </div>
  )
}

export const Route = createRootRoute({
  component: RootLayout,
})
