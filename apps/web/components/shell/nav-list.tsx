"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { NAV_ITEMS, isActivePath } from "@/components/shell/nav-items";

export function NavList({
  collapsed = false,
  onNavigate,
}: {
  collapsed?: boolean;
  onNavigate?: () => void;
}) {
  const pathname = usePathname() ?? "/";
  return (
    <ul className="space-y-0.5">
      {NAV_ITEMS.map((item) => {
        const active = isActivePath(pathname, item.href);
        const Icon = item.icon;
        const planned = item.availability === "planned";
        return (
          <li key={item.href}>
            <Link
              href={item.href}
              onClick={onNavigate}
              aria-current={active ? "page" : undefined}
              title={collapsed ? `${item.label}${planned ? " (planned)" : ""}` : undefined}
              className={`group relative flex h-9 items-center gap-3 rounded-md px-2.5 text-sm transition-colors ${
                active
                  ? "bg-surface text-fg"
                  : "text-fg-muted hover:bg-surface/60 hover:text-fg"
              } ${collapsed ? "justify-center" : ""}`}
            >
              {active && (
                <span
                  aria-hidden
                  className="absolute inset-y-1.5 left-0 w-0.5 rounded-full bg-accent"
                />
              )}
              <Icon aria-hidden className={`size-4 shrink-0 ${active ? "text-accent" : ""}`} />
              {collapsed ? (
                <span className="sr-only">
                  {item.label}
                  {planned && " (planned)"}
                </span>
              ) : (
                <>
                  <span className="truncate">{item.label}</span>
                  {planned && (
                    <span className="ml-auto rounded-sm border border-border px-1.5 py-px font-mono text-[9.5px] uppercase tracking-wider text-fg-subtle">
                      Planned
                    </span>
                  )}
                </>
              )}
            </Link>
          </li>
        );
      })}
    </ul>
  );
}
