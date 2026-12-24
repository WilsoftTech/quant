/** Display formatting. Kampala (EAT, UTC+3) is the initial user-facing timezone. */
export const DISPLAY_TIMEZONE = "Africa/Kampala";

const dateTimeFormatter = new Intl.DateTimeFormat("en-GB", {
  timeZone: DISPLAY_TIMEZONE,
  year: "numeric",
  month: "short",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

export function formatDateTime(value: string | Date | null | undefined): string {
  if (!value) return "—";
  const date = typeof value === "string" ? new Date(value) : value;
  if (Number.isNaN(date.getTime())) return "—";
  return `${dateTimeFormatter.format(date)} EAT`;
}

export function formatLatency(ms: number | null | undefined): string {
  return ms === null || ms === undefined ? "—" : `${ms} ms`;
}

export function humanize(value: string): string {
  return value
    .toLowerCase()
    .split("_")
    .map((word, index) => (index === 0 ? word.charAt(0).toUpperCase() + word.slice(1) : word))
    .join(" ");
}

const DECIMAL = /^(-?)(\d+)(?:\.(\d+))?$/;
const SCIENTIFIC = /^(-?)(\d+)(?:\.(\d+))?[eE]([+-]?\d{1,3})$/;

/** Python writes small decimals as "1.000E-7". Expand that to plain digits (string math). */
export function plainDecimal(value: string): string {
  const text = value.trim();
  const match = SCIENTIFIC.exec(text);
  if (!match) return text;
  const [, sign, int, frac = "", exponent] = match;
  const point = int.length + Number(exponent);
  const digits = (int + frac).padStart(int.length + frac.length + Math.max(0, 1 - point), "0");
  const cut = Math.max(point, 1);
  const whole = digits.slice(0, cut).padEnd(cut, "0");
  const rest = digits.slice(cut);
  return `${sign}${whole}${rest ? `.${rest}` : ""}`;
}

/** Round the digit string `int.frac` half-up to `digits` fractional digits (string math). */
function roundHalfUp(int: string, frac: string, digits: number): [string, string] {
  const combined = (int + frac.slice(0, digits)).split("");
  if (Number(frac.charAt(digits)) >= 5) {
    let index = combined.length - 1;
    while (index >= 0 && combined[index] === "9") {
      combined[index] = "0";
      index -= 1;
    }
    if (index < 0) combined.unshift("1");
    else combined[index] = String(Number(combined[index]) + 1);
  }
  const joined = combined.join("");
  const cut = joined.length - digits;
  return [joined.slice(0, cut) || "0", joined.slice(cut)];
}

/**
 * Display a decimal string from the API ("4313.00", "156.540000000000000000") with digit
 * grouping. Works on the string only: money never passes through a binary float. Trailing
 * zeros are trimmed down to `minFractionDigits`; extra digits round half-up for display.
 */
export function formatDecimal(
  value: string | null | undefined,
  { minFractionDigits = 0, maxFractionDigits = 8 }: { minFractionDigits?: number; maxFractionDigits?: number } = {},
): string {
  if (value === null || value === undefined) return "—";
  const match = DECIMAL.exec(plainDecimal(value));
  if (!match) return value;
  const sign = match[1];
  let int = match[2];
  let frac = match[3] ?? "";
  if (frac.length > maxFractionDigits) [int, frac] = roundHalfUp(int, frac, maxFractionDigits);
  int = int.replace(/^0+(?=\d)/, "");
  frac = frac.replace(/0+$/, "");
  if (frac.length < minFractionDigits) frac = frac.padEnd(minFractionDigits, "0");
  const grouped = int.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const isZero = /^0*$/.test(int + frac);
  return `${isZero ? "" : sign}${grouped}${frac ? `.${frac}` : ""}`;
}

/**
 * A ratio string as a percentage, using string math only: "0.978" → "97.8 %", and signed
 * ratios keep their sign ("-0.0022988506" → "-0.23 %"). A value that rounds to zero has no sign.
 */
export function formatRatioAsPercent(value: string | null | undefined, fractionDigits = 1): string {
  if (value === null || value === undefined) return "—";
  const match = DECIMAL.exec(plainDecimal(value));
  if (!match) return value;
  const frac = (match[3] ?? "").padEnd(2, "0");
  const shifted = `${match[1] ?? ""}${match[2]}${frac.slice(0, 2)}${frac.length > 2 ? `.${frac.slice(2)}` : ""}`;
  const percent = formatDecimal(shifted, {
    minFractionDigits: fractionDigits,
    maxFractionDigits: fractionDigits,
  });
  return `${percent} %`;
}
