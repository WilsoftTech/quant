# Wilsoft Quant: Design System

A dark, institutional, data-dense trading terminal. Every visual decision serves **clarity of financial information**. Decoration comes second, and nothing decorative may compete with a number.

The source of truth for token values is `apps/web/app/globals.css` (`@theme`). This document explains how to use them. If the two disagree, fix whichever one is wrong in the same change.

## 1. Colour tokens

| Token (Tailwind utility) | Value | Use |
|---|---|---|
| `bg` | `#080C14` | App background |
| `bg-elevated` | `#0D1420` | Sidebar, top bar, secondary panels |
| `surface` | `#131D2B` | Cards, panels, table headers |
| `surface-hover` | `#182436` | Hover state of interactive surfaces |
| `border` | `#243244` | Default 1px dividers and panel borders |
| `border-strong` | `#33455C` | Emphasised borders, focused containers |
| `accent` | `#00D4A0` | Brand, primary action, active navigation, focus ring |
| `info` | `#6AA0F9` | Informational, links, neutral highlights |
| `fg` | `#F1F5F9` | Primary text and figures |
| `fg-muted` | `#94A3B8` | Secondary text, labels |
| `fg-subtle` | `#8090A5` | Tertiary text, metadata, table headers |
| `positive` | `#22C55E` | Healthy, profitable, gains |
| `negative` | `#F46C6C` | Failed, loss, errors |
| `warning` | `#F59E0B` | Degraded, stale, simulation, caution |
| `*-muted` | 12% alpha of the base | Badge and banner backgrounds |

**Rules**
* Colour never carries meaning alone. Every status also has text or an icon (for example, a "Degraded" label next to the amber dot).
* **Simulation data is always amber** and labelled "Simulation data". Live data is labelled "Live data". Never style mock data as live.
* Use green/red only for financial direction or health, not for decoration.
* The interface is dark-only (`color-scheme: dark`). There is no light theme in Phase 01.
* Every text token passes WCAG AA (4.5:1) on `bg`, `bg-elevated`, `surface` and `surface-hover`. The tone tokens also pass on their own `*-muted` badge background composited over each of those four (worst case: `negative` on `surface-hover`, 4.55:1). Phase 04 raised `fg-subtle` (was `#64748B`, 3.9:1), `info` (was `#3B82F6`) and `negative` (was `#EF4444`) after a real-browser axe audit. Check a new token or pairing with axe before using it for text.
* Charts read colours from `CHART_COLORS` in `components/charts/time-series-chart.tsx` (a canvas cannot read CSS variables). Keep it in step with `globals.css`.

## 2. Typography

| Role | Family | Token | Notes |
|---|---|---|---|
| Display / headings / brand | Space Grotesk | `font-display` | Page titles, panel titles, wordmark |
| Interface / body | Geist | `font-sans` (default) | All UI text |
| Figures / IDs / code | IBM Plex Mono 400/500/600 | `font-mono`, `.figure` | Prices, amounts, rates, versions, request IDs |

* Fonts are self-hosted via `next/font` (no runtime requests to Google).
* **Every financial figure uses `.figure`** (monospaced, `tabular-nums`, `slashed-zero`) so columns align and `0`/`O` cannot be confused.
* Scale: 11px metadata · 12px labels/table · 13–14px body · 16px panel titles · 20–24px page titles. Use uppercase with letter-spacing only for small labels.
* Figures are displayed from backend **decimal strings**. The frontend never does authoritative arithmetic and never parses money into a JS `number` for calculation.

## 3. Layout and breakpoints

Tailwind defaults: `sm` 640px · `md` 768px · `lg` 1024px · `xl` 1280px.

| Width | Shell behaviour |
|---|---|
| `< md` | No sidebar. The top bar has a menu button that opens a modal navigation drawer (focus moved in, Escape closes, focus restored). |
| `≥ md` | Persistent sidebar, collapsible from 15rem to 4.25rem (state persisted in `localStorage` key `wq.sidebar.collapsed`). |
| `≥ lg` | Wider page gutters (`px-8`), top-bar context text visible. |

* Layout variables: `--sidebar-width`, `--sidebar-width-collapsed`, `--topbar-height` (3.5rem).
* Content uses a responsive grid of panels. Dense tables scroll horizontally inside their panel and never overflow the page. `Panel` carries `min-w-0` so a wide table cannot stretch a grid column; give any other grid child that holds a table `min-w-0` too.
* A wrapper that scrolls must be reachable by keyboard: spread `scrollRegion(label)` (`components/ui/scroll-region.ts`) onto it. That makes it a named, focusable region with the standard focus ring. Do not add it to a wrapper that never scrolls; a useless tab stop is worse than none.
* Verified at 390 px on the audited pages (Overview, Markets, Opportunities, Merchants, Analytics, Settings): none scrolls sideways. `/settings/cost-profiles` has not been checked on a phone.
* Radii: `sm` 4px (badges, focus ring) · `md` 6px (controls) · `lg` 10px (panels).

## 4. Component conventions

| Component | Location | Convention |
|---|---|---|
| `Panel` | `components/ui/panel.tsx` | Title, optional description and actions; `surface` background, `border`, `rounded-lg` |
| `Badge`, `DataModeBadge` | `components/ui/badge.tsx` | Tones: neutral / accent / info / positive / negative / warning. Always contains text. |
| `LoadingState`, `ErrorState`, `EmptyState` | `components/ui/states.tsx` | Every data region renders exactly one of loading / error / empty / data. Errors say what failed and offer a retry; they never show stack traces. |
| `CapabilityBadge` | `features/overview/capability-badge.tsx` | Maps provider capability statuses (VERIFIED_LIVE, …) to tone and label |
| `TimeSeriesChart` | `components/charts/time-series-chart.tsx` | Lightweight Charts line or histogram series in EAT. A `<figure>` named by a hidden caption; dashed lines tell series apart; gaps are never interpolated. Values reach it only through `lib/charts/adapter.ts` ([ADR 0013](docs/decisions/0013-chart-library-lightweight-charts.md)). Pair every chart with a table of the same data. |
| `Drawer` | `components/ui/drawer.tsx` | Modal side sheet (`role="dialog"`, `aria-modal`): focus moves in and is trapped, Escape and the backdrop close it, focus returns to the opener. Up to 40rem wide, full width on phones. |
| `scrollRegion` | `components/ui/scroll-region.ts` | Props for a keyboard-reachable horizontal scroll wrapper |
| Shell | `components/shell/*` | `NAV_ITEMS` is the single navigation definition. Unbuilt sections are marked *planned* with their phase. |

* **Never display a fabricated value.** If data is unavailable, say so. Stale data stays visible but is marked stale with its timestamp.
* Timestamps display in **Africa/Kampala (EAT)** with the zone shown.
* Feature code lives in `features/<area>/`. Primitives in `components/` stay free of business logic.

## 5. Motion

* Library: Framer Motion only (`MotionConfig reducedMotion="user"`). GSAP is not used ([ADR 0014](docs/decisions/0014-motion-polling-compression.md)). Charts do not animate.
* Purpose only: orientation (sidebar collapse, drawer), state change (status transitions). No looping or attention-seeking animation on financial figures.
* Duration 150–250ms, easing `--ease-out-quant` (`cubic-bezier(0.22, 1, 0.36, 1)`).
* `prefers-reduced-motion: reduce` disables transitions and animations globally (CSS) and in Framer Motion.

## 6. Accessibility (target WCAG 2.2 AA)

* A skip link to `#main-content` is the first focusable element.
* Visible `:focus-visible` ring (2px accent) on all interactive elements.
* Landmarks: `nav` (labelled), `header`, `main`, `footer`. The mobile drawer is `role="dialog"` with `aria-modal`.
* Text contrast: every text token passes AA on every background token (§1).
* Status regions use `aria-live="polite"`. Icons are `aria-hidden` and paired with text.
* Touch targets are at least 36px (`size-9`) in the shell.
* Charts are named figures with a data table alongside. Wide tables scroll inside focusable, named regions (`scrollRegion`).
* **Audited in Phase 04.** axe-core runs in the unit tests (structure; jsdom cannot judge contrast or scrolling) and in headless Chrome with every rule on, at 1440 px and 390 px. Result: zero violations on every audited page (Overview, Markets, Opportunities and its drawer, Merchants, Analytics, Settings). `/settings/cost-profiles` was not part of the browser audit. The same pass checked full keyboard order, drawer focus trap and restore, and reduced motion. See the [Phase 04 report](docs/phases/PHASE_04_IMPLEMENTATION_REPORT.md).
* **Not yet done:** a pass with a real screen reader (NVDA or VoiceOver). The accessible names, roles and live regions it would rely on are tested; how they sound is not.
