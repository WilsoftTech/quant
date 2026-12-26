import {
  Activity,
  BarChart3,
  Bell,
  BrainCircuit,
  FlaskConical,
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
    description: "Live advertisement feed per payment method, ingestion status and alerts.",
  },
  {
    href: "/opportunities",
    label: "Opportunities",
    icon: Target,
    availability: "available",
    phase: "Phase 03",
    description: "Buy-then-sell cycles with a full cost breakdown; gross only until costs are verified.",
  },
  {
    href: "/portfolio",
    label: "Portfolio",
    icon: Wallet,
    availability: "available",
    phase: "Phase 07",
    description: "Real balances per account, capital allocation, realised results; USDT at the conservative bid.",
  },
  {
    href: "/transactions",
    label: "Transactions",
    icon: ListOrdered,
    availability: "available",
    phase: "Phase 07",
    description: "Double-entry ledger and reconciliation of P2P and mobile-money flows.",
  },
  {
    href: "/analytics",
    label: "Analytics",
    icon: BarChart3,
    availability: "available",
    phase: "Phase 04",
    description: "Daily gross spreads, best hours, rail comparison and provider uptime.",
  },
  {
    href: "/merchants",
    label: "Merchants",
    icon: Store,
    availability: "available",
    phase: "Phase 03",
    description: "Pseudonymous counterparties with a reliability score from 30-day statistics.",
  },
  {
    href: "/alerts",
    label: "Alerts",
    icon: Bell,
    availability: "available",
    phase: "Phase 05",
    description: "Telegram alerts: rules in effect, deliveries, suppressions and failures.",
  },
  {
    href: "/paper-trading",
    label: "Paper trading",
    icon: FlaskConical,
    availability: "available",
    phase: "Phase 06",
    description: "Simulated strategy runs: backtests, the forward paper runner and their assumptions.",
  },
  {
    href: "/ai",
    label: "AI Intelligence",
    icon: BrainCircuit,
    availability: "available",
    phase: "Phase 08",
    description: "Statistical anomalies and AI commentary grounded in stored facts; never advice.",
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
