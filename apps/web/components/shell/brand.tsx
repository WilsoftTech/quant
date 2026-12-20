export function BrandMark({ className = "size-8" }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" aria-hidden className={className}>
      <rect x="1" y="1" width="30" height="30" rx="7" fill="#0D1420" stroke="#243244" />
      <path
        d="M9 21.5 13 12l3.2 7.3L19.3 12l3.7 9.5"
        fill="none"
        stroke="#00D4A0"
        strokeWidth="2.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="23" cy="21.5" r="1.6" fill="#3B82F6" />
    </svg>
  );
}

export function BrandWordmark({ showTagline = true }: { showTagline?: boolean }) {
  return (
    <div className="min-w-0 leading-none">
      <p className="font-display text-[15px] font-bold tracking-[0.14em] text-fg">
        WILSOFT <span className="text-accent">QUANT</span>
      </p>
      {showTagline && (
        <p className="mt-1 truncate text-[10.5px] tracking-wide text-fg-subtle">
          Market Intelligence. Precision Trading.
        </p>
      )}
    </div>
  );
}
