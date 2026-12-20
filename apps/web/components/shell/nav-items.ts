import {
  Activity,
  BarChart3,
  Bell,
  BrainCircuit,
  LayoutDashboard,
  ListOrdered,
  Settings,
  Store,
  Target,
  Wallet,
  type LucideIcon,
} from "lucide-react";

export type NavAvailability = "available" | "planned";

export interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  availability: NavAvailability;
  /** Roadmap phase that delivers the full feature (see ROADMAP.md). */
  phase: string;
  description: string;
}

export const NAV_ITEMS: readonly NavItem[] = [
  {
    href: "/",
    label: "Overview",
    icon: LayoutDashboard,
    availability: "available",
    phase: "Phase 01",
    description: "System health, provider status and data mode.",
  },
  {
    href: "/markets",
    label: "P2P Markets",
    icon: Activity,
    availability: "available",
    phase: "Phase 02",
    description: "Supported markets and payment methods. Live advertisement feed in Phase 02.",
  },
  {
    href: "/opportunities",
    label: "Opportunities",
    icon: Target,
    availability: "planned",
    phase: "Phase 03",
    description: "USDT arbitrage detection with full cost and net profitability analysis.",
  },
  {
    href: "/portfolio",
    label: "Portfolio",
    icon: Wallet,
    availability: "planned",
    phase: "Phase 07",
    description: "Capital allocation and positions across assets and payment rails.",
  },
  {
    href: "/transactions",
    label: "Transactions",
    icon: ListOrdered,
    availability: "planned",
    phase: "Phase 07",
    description: "Double-entry ledger and reconciliation of P2P and mobile-money flows.",
  },
  {
    href: "/analytics",
    label: "Analytics",
    icon: BarChart3,
    availability: "planned",
    phase: "Phase 04",
    description: "Historical spreads, liquidity and price behaviour by payment method.",
  },
  {
    href: "/merchants",
    label: "Merchants",
    icon: Store,
    availability: "planned",
    phase: "Phase 03",
    description: "Merchant reliability scoring from completion rates and order history.",
  },
  {
    href: "/alerts",
    label: "Alerts",
    icon: Bell,
    availability: "planned",
    phase: "Phase 05",
    description: "Telegram notifications for qualifying opportunities.",
  },
  {
    href: "/ai",
    label: "AI Intelligence",
    icon: BrainCircuit,
    availability: "planned",
    phase: "Phase 08",
    description: "AI-assisted market commentary and anomaly detection.",
  },
  {
    href: "/settings",
    label: "Settings",
    icon: Settings,
    availability: "available",
    phase: "Phase 01",
    description: "Read-only view of the backend configuration and safety posture.",
  },
] as const;

export function findNavItem(href: string): NavItem | undefined {
  return NAV_ITEMS.find((item) => item.href === href);
}

export function isActivePath(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}
