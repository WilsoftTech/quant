/**
 * Props for a horizontally scrolling wrapper (wide tables on small screens).
 *
 * A scrollable region must be reachable by keyboard, or people who cannot use a pointer cannot
 * scroll it (axe: scrollable-region-focusable). The region is focusable, named, and gets the same
 * focus ring as other controls (see `[data-scroll-region]` in app/globals.css).
 */
export function scrollRegion(label: string, className = "overflow-x-auto") {
  return {
    tabIndex: 0,
    role: "region",
    "aria-label": label,
    "data-scroll-region": "",
    className,
  } as const;
}
