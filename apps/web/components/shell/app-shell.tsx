"use client";

import { AnimatePresence, MotionConfig, motion } from "framer-motion";
import { Menu, PanelLeftClose, PanelLeftOpen, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { BrandMark, BrandWordmark } from "@/components/shell/brand";
import { NavList } from "@/components/shell/nav-list";
import { EnvironmentBadge, ProviderStatusBadge } from "@/components/shell/status-indicators";
import { usePersistentFlag } from "@/hooks/use-persistent-flag";

export const SIDEBAR_STORAGE_KEY = "wq.sidebar.collapsed";

export function AppShell({ children }: { children: ReactNode }) {
  const [collapsed, setCollapsed] = usePersistentFlag(SIDEBAR_STORAGE_KEY);
  const [mobileOpen, setMobileOpen] = useState(false);
  const closeMobile = useCallback(() => setMobileOpen(false), []);

  return (
    <MotionConfig reducedMotion="user" transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}>
      <a
        href="#main-content"
        className="sr-only z-50 rounded-md bg-accent px-3 py-2 text-sm font-medium text-bg focus:not-sr-only focus:fixed focus:left-3 focus:top-3"
      >
        Skip to content
      </a>
      <div className="flex min-h-dvh">
        {/* Desktop sidebar */}
        <motion.aside
          aria-label="Primary"
          initial={false}
          animate={{ width: collapsed ? "var(--sidebar-width-collapsed)" : "var(--sidebar-width)" }}
          className="sticky top-0 hidden h-dvh shrink-0 flex-col border-r border-border bg-bg-elevated md:flex"
          data-collapsed={collapsed}
        >
          <div
            className={`flex h-[var(--topbar-height)] items-center gap-2.5 border-b border-border ${collapsed ? "justify-center px-2" : "px-4"}`}
          >
            <BrandMark className="size-7 shrink-0" />
            {!collapsed && <BrandWordmark showTagline={false} />}
          </div>
          <nav aria-label="Main navigation" className="flex-1 overflow-y-auto p-2">
            <NavList collapsed={collapsed} />
          </nav>
          <div className="border-t border-border p-2">
            <button
              type="button"
              onClick={() => setCollapsed(!collapsed)}
              aria-expanded={!collapsed}
              aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
              className={`flex h-9 w-full items-center gap-3 rounded-md px-2.5 text-sm text-fg-muted transition-colors hover:bg-surface hover:text-fg ${collapsed ? "justify-center" : ""}`}
            >
              {collapsed ? (
                <PanelLeftOpen aria-hidden className="size-4" />
              ) : (
                <>
                  <PanelLeftClose aria-hidden className="size-4" />
                  <span>Collapse</span>
                </>
              )}
            </button>
          </div>
        </motion.aside>

        <div className="flex min-w-0 flex-1 flex-col">
          <TopBar onOpenMenu={() => setMobileOpen(true)} menuOpen={mobileOpen} />
          <main id="main-content" tabIndex={-1} className="flex-1 px-4 py-6 sm:px-6 lg:px-8">
            {children}
          </main>
          <footer className="border-t border-border px-4 py-3 text-[11px] text-fg-subtle sm:px-6 lg:px-8">
            Wilsoft Labs · Read-only foundation build. No trades, transfers or escrow actions are
            possible.
          </footer>
        </div>
      </div>
      <MobileNav open={mobileOpen} onClose={closeMobile} />
    </MotionConfig>
  );
}

function TopBar({ onOpenMenu, menuOpen }: { onOpenMenu: () => void; menuOpen: boolean }) {
  return (
    <header className="sticky top-0 z-30 flex h-[var(--topbar-height)] items-center gap-3 border-b border-border bg-bg/85 px-4 backdrop-blur sm:px-6 lg:px-8">
      <button
        type="button"
        onClick={onOpenMenu}
        aria-label="Open navigation menu"
        aria-expanded={menuOpen}
        aria-controls="mobile-navigation"
        className="-ml-1 inline-flex size-9 items-center justify-center rounded-md text-fg-muted hover:bg-surface hover:text-fg md:hidden"
      >
        <Menu aria-hidden className="size-5" />
      </button>
      <div className="flex min-w-0 items-center gap-2 md:hidden">
        <BrandMark className="size-6 shrink-0" />
        <span className="hidden font-display text-sm font-bold tracking-[0.14em] min-[400px]:inline">
          W<span className="text-accent">Q</span>
        </span>
      </div>
      <p className="hidden truncate text-xs text-fg-subtle lg:block">
        Market Intelligence. Precision Trading.
      </p>
      <div className="ml-auto flex min-w-0 items-center gap-2">
        <div className="hidden sm:block">
          <EnvironmentBadge />
        </div>
        <ProviderStatusBadge />
      </div>
    </header>
  );
}

function MobileNav({ open, onClose }: { open: boolean; onClose: () => void }) {
  const panelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const previouslyFocused = document.activeElement as HTMLElement | null;
    panelRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    const { overflow } = document.body.style;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = overflow;
      previouslyFocused?.focus();
    };
  }, [open, onClose]);

  return (
    <AnimatePresence>
      {open && (
        <div className="fixed inset-0 z-40 md:hidden">
          <motion.div
            className="absolute inset-0 bg-bg/70 backdrop-blur-sm"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            aria-hidden
          />
          <motion.div
            id="mobile-navigation"
            ref={panelRef}
            role="dialog"
            aria-modal="true"
            aria-label="Navigation"
            tabIndex={-1}
            className="absolute inset-y-0 left-0 flex w-[min(18rem,85vw)] flex-col border-r border-border bg-bg-elevated outline-none"
            initial={{ x: "-100%" }}
            animate={{ x: 0 }}
            exit={{ x: "-100%" }}
          >
            <div className="flex h-[var(--topbar-height)] items-center justify-between border-b border-border px-4">
              <div className="flex items-center gap-2.5">
                <BrandMark className="size-7" />
                <BrandWordmark />
              </div>
              <button
                type="button"
                onClick={onClose}
                aria-label="Close navigation menu"
                className="inline-flex size-9 items-center justify-center rounded-md text-fg-muted hover:bg-surface hover:text-fg"
              >
                <X aria-hidden className="size-5" />
              </button>
            </div>
            <nav aria-label="Main navigation" className="flex-1 overflow-y-auto p-2">
              <NavList onNavigate={onClose} />
            </nav>
            <div className="border-t border-border p-3">
              <EnvironmentBadge />
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
