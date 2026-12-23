import type { Tone } from "@/components/ui/badge";
import { formatDecimal, humanize } from "@/lib/format";
import type {
  RouteStep,
  SettlementRoute,
  TariffBracket,
  TariffVersionView,
  VerificationStatus,
} from "@/types/api";

export const STATUS: Record<VerificationStatus, { tone: Tone; label: string }> = {
  VERIFIED: { tone: "positive", label: "Verified" },
  PENDING_VERIFICATION: { tone: "warning", label: "Pending verification" },
  REJECTED: { tone: "negative", label: "Rejected" },
  NOT_YET_EFFECTIVE: { tone: "info", label: "Not yet effective" },
  EXPIRED: { tone: "negative", label: "Expired" },
  REVERIFY: { tone: "warning", label: "Check again" },
};

export const SERVICE: Record<string, string> = {
  P2P_TAKER: "P2P taker fee",
  P2P_MAKER: "P2P maker fee",
  WALLET_SEND: "Send from wallet",
  WALLET_RECEIVE: "Receive to wallet",
  WALLET_TO_BANK: "Wallet to bank",
  AGENT_WITHDRAWAL: "Agent cash withdrawal",
  WITHDRAWAL_TAX: "Withdrawal tax",
  BANK_SEND: "Bank transfer out",
  BANK_RECEIVE: "Bank transfer in",
  BANK_TO_WALLET: "Bank to wallet",
  BANK_CASH_WITHDRAWAL: "Bank cash withdrawal",
};

export const OUTCOME: Record<SettlementRoute["outcome"], string> = {
  WALLET_RETAINED: "Proceeds stay in the receiving wallet",
  RETURNED_TO_BUY_RAIL: "Proceeds move back to the buy rail",
  MOVED_ELSEWHERE: "Proceeds move to another account",
  CASH_WITHDRAWN: "Proceeds are withdrawn as cash",
};

const RAIL: Record<string, string> = {
  MTNMobileMoney: "MTN Mobile Money",
  airtelmoney: "Airtel Money",
  BANK: "Bank transfer",
};

export function railName(id: string | null): string {
  return id === null ? "Binance P2P" : (RAIL[id] ?? id);
}

export function serviceName(service: string): string {
  return SERVICE[service] ?? humanize(service);
}

export function stepText(step: RouteStep): string {
  const rail = railName(step.rail);
  switch (step.action) {
    case "PAY_SELLER":
      return `Pay the seller from ${rail}`;
    case "RECEIVE_PAYMENT":
      return `Receive the buyer's payment on ${rail}`;
    case "MOVE_FUNDS":
      return `Move the proceeds from ${rail} to ${railName(step.to_rail)}`;
    case "CASH_WITHDRAWAL":
      return `Withdraw cash from ${rail}`;
  }
}

export const isZero = (value: string) => /^0*(\.0*)?$/.test(value);

/** Exact percentage of a ratio string: "0.005" becomes "0.5 %". String math, never a float. */
export function exactPercent(ratio: string): string {
  const [int, frac = ""] = ratio.split(".");
  const padded = frac.padEnd(2, "0");
  return `${formatDecimal(`${int}${padded.slice(0, 2)}.${padded.slice(2) || "0"}`, { maxFractionDigits: 18 })} %`;
}

const positive = (value: string | null): value is string => value !== null && !isZero(value);

/** Whether the bracket charges nothing on any amount, as the API computes it. */
export const isFree = (bracket: TariffBracket) =>
  (bracket.maximum !== null && isZero(bracket.maximum)) ||
  (isZero(bracket.fixed) && isZero(bracket.ratio) && !positive(bracket.minimum));

/** A charge of the minimum alone: no fixed or percentage part, but a positive minimum. */
const minimumOnly = (bracket: TariffBracket) =>
  !isFree(bracket) && isZero(bracket.fixed) && isZero(bracket.ratio);

/** "500", "0.5 % of the amount", "100 + 1 % (min 300, max 5,000)". A free bracket says so. */
export function chargeText(bracket: TariffBracket): string {
  if (isFree(bracket)) return "Free";
  // Without a fixed or percentage part the charge is always the minimum.
  if (minimumOnly(bracket)) return formatDecimal(bracket.minimum ?? "0");
  const parts: string[] = [];
  if (!isZero(bracket.fixed)) parts.push(formatDecimal(bracket.fixed));
  if (!isZero(bracket.ratio)) parts.push(exactPercent(bracket.ratio));
  const limits = [
    bracket.minimum !== null && `min ${formatDecimal(bracket.minimum)}`,
    bracket.maximum !== null && `max ${formatDecimal(bracket.maximum)}`,
  ].filter(Boolean);
  return `${parts.join(" + ")}${limits.length ? ` (${limits.join(", ")})` : ""}`;
}

/** One-line summary of a tariff for its collapsed card. */
export function chargeSummary({ brackets, fee_currency }: TariffVersionView): string {
  if (brackets.length === 0) return "Charge unknown";
  if (brackets.length > 1) return `${brackets.length} brackets`;
  const [bracket] = brackets;
  const text = chargeText(bracket);
  return isZero(bracket.fixed) && !minimumOnly(bracket) ? text : `${text} ${fee_currency}`;
}

const DATE = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  day: "2-digit",
  month: "short",
  year: "numeric",
});

/** A calendar date ("2026-12-21") without shifting it across time zones. */
export function formatDate(value: string | null | undefined, missing = "not stated"): string {
  return value ? DATE.format(new Date(`${value}T00:00:00Z`)) : missing;
}

export function deductionText(version: TariffVersionView): string {
  switch (version.deduction) {
    case "ADDED_TO_DEBIT":
      return "Charged on top of the amount";
    case "DEDUCTED_FROM_AMOUNT":
      return "Taken out of the amount";
    case null:
      return "Not stated by the source";
  }
}

export const verifiedReview = (version: Pick<TariffVersionView, "reviews">) =>
  version.reviews[0]?.decision === "VERIFIED" ? version.reviews[0] : undefined;
