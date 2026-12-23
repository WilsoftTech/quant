import { plainDecimal } from "@/lib/format";

const DECIMAL = /^(-?)(\d+)(?:\.(\d+))?$/;

function parts(value: string): { negative: boolean; int: string; frac: string } | null {
  const match = DECIMAL.exec(plainDecimal(value));
  if (!match) return null;
  const int = match[2].replace(/^0+(?=\d)/, "");
  const frac = (match[3] ?? "").replace(/0+$/, "");
  const zero = /^0*$/.test(int + frac);
  return { negative: match[1] === "-" && !zero, int, frac };
}

function compareMagnitude(a: { int: string; frac: string }, b: { int: string; frac: string }): number {
  if (a.int.length !== b.int.length) return a.int.length < b.int.length ? -1 : 1;
  if (a.int !== b.int) return a.int < b.int ? -1 : 1;
  const width = Math.max(a.frac.length, b.frac.length);
  const fa = a.frac.padEnd(width, "0");
  const fb = b.frac.padEnd(width, "0");
  return fa === fb ? 0 : fa < fb ? -1 : 1;
}

/**
 * Compare two decimal strings exactly (string math, never a binary float): -1, 0 or 1.
 * A value that is not a decimal sorts after every decimal, so missing data never ranks first.
 */
export function compareDecimal(a: string | null | undefined, b: string | null | undefined): number {
  const pa = a == null ? null : parts(a);
  const pb = b == null ? null : parts(b);
  if (!pa || !pb) return pa ? -1 : pb ? 1 : 0;
  if (pa.negative !== pb.negative) return pa.negative ? -1 : 1;
  const magnitude = compareMagnitude(pa, pb);
  return pa.negative ? -magnitude : magnitude;
}

/** True when `value` is a decimal string strictly above zero. */
export function isPositiveDecimal(value: string | null | undefined): boolean {
  return compareDecimal(value, "0") === 1 && value != null && parts(value) !== null;
}
