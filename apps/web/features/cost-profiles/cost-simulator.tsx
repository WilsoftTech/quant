"use client";

import { Calculator } from "lucide-react";
import { useId, useRef, useState, type FormEvent, type ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { scrollRegion } from "@/components/ui/scroll-region";
import { ErrorState } from "@/components/ui/states";
import { ApiError, type ApiClient } from "@/lib/api/client";
import { formatDecimal } from "@/lib/format";
import type {
  CostSimulationInput,
  CostSimulationView,
  P2PRole,
  SimulatedCharge,
  TradingPair,
} from "@/types/api";

import { OUTCOME, isZero, railName } from "./labels";

const CONTROL =
  "h-9 w-full rounded-md border border-border bg-surface px-2.5 text-sm text-fg placeholder:text-fg-subtle";
const AMOUNT = /^\d{1,10}(\.\d{1,8})?$/;

type Result =
  | { status: "idle" | "loading" }
  | { status: "error"; error: ApiError }
  | { status: "done"; data: CostSimulationView };

function Field({ label, id, children }: { label: string; id: string; children: ReactNode }) {
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="block text-[11px] font-medium text-fg-muted">
        {label}
      </label>
      {children}
    </div>
  );
}

export function CostSimulator({
  client,
  rails,
  pair,
}: {
  client: ApiClient;
  rails: string[];
  pair: TradingPair;
}) {
  const id = useId();
  const [input, setInput] = useState<CostSimulationInput>({
    buy_rail: rails[0] ?? "",
    sell_rail: rails[0] ?? "",
    quantity: "",
    buy_price: "",
    sell_price: "",
    buy_role: "TAKER",
    sell_role: "TAKER",
  });
  const [invalid, setInvalid] = useState<string | null>(null);
  const [result, setResult] = useState<Result>({ status: "idle" });
  const latest = useRef(0);

  // An edit makes any result, shown or still pending, describe inputs no longer on screen.
  const set = <K extends keyof CostSimulationInput>(key: K, value: CostSimulationInput[K]) => {
    latest.current += 1;
    setResult({ status: "idle" });
    setInput((current) => ({ ...current, [key]: value }));
  };

  async function submit(event: FormEvent) {
    event.preventDefault();
    const amounts = [input.quantity, input.buy_price, input.sell_price];
    if (amounts.some((value) => !AMOUNT.test(value) || isZero(value))) {
      setInvalid("Enter a quantity and both prices as positive numbers, without separators.");
      return;
    }
    setInvalid(null);
    setResult({ status: "loading" });
    const request = ++latest.current;
    try {
      const { data } = await client.costSimulation(input);
      if (request === latest.current) setResult({ status: "done", data });
    } catch (error) {
      if (request !== latest.current) return;
      setResult({
        status: "error",
        error: error instanceof ApiError ? error : new ApiError("network", "Unexpected client error."),
      });
    }
  }

  const amountField = (key: "quantity" | "buy_price" | "sell_price", label: string, example: string) => (
    <Field label={label} id={`${id}-${key}`}>
      <input
        id={`${id}-${key}`}
        className={`${CONTROL} figure`}
        inputMode="decimal"
        autoComplete="off"
        placeholder={example}
        value={input[key]}
        onChange={(event) => set(key, event.target.value.trim())}
        aria-describedby={invalid ? `${id}-error` : undefined}
      />
    </Field>
  );
  const railField = (key: "buy_rail" | "sell_rail", label: string) => (
    <Field label={label} id={`${id}-${key}`}>
      <select
        id={`${id}-${key}`}
        className={CONTROL}
        value={input[key]}
        onChange={(event) => set(key, event.target.value)}
      >
        {rails.map((rail) => (
          <option key={rail} value={rail}>
            {railName(rail)}
          </option>
        ))}
      </select>
    </Field>
  );
  const roleField = (key: "buy_role" | "sell_role", label: string) => (
    <Field label={label} id={`${id}-${key}`}>
      <select
        id={`${id}-${key}`}
        className={CONTROL}
        value={input[key]}
        onChange={(event) => set(key, event.target.value as P2PRole)}
      >
        <option value="TAKER">Taker (answer an ad)</option>
        <option value="MAKER">Maker (post an ad)</option>
      </select>
    </Field>
  );

  return (
    <Panel
      title="Cost simulator"
      description="What each step would charge at prices you enter. Costs only: hypothetical prices never produce a profit figure."
    >
      <form onSubmit={(event) => void submit(event)} noValidate className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {railField("buy_rail", "Pay the seller with")}
          {railField("sell_rail", "Get paid on")}
          {roleField("buy_role", "Buy order as")}
          {roleField("sell_role", "Sell order as")}
          {amountField("quantity", `Quantity (${pair.asset})`, "e.g. 200")}
          {amountField("buy_price", `Buy price (${pair.fiat})`, `${pair.fiat} per ${pair.asset}`)}
          {amountField("sell_price", `Sell price (${pair.fiat})`, `${pair.fiat} per ${pair.asset}`)}
          <div className="flex items-end">
            <button
              type="submit"
              disabled={result.status === "loading"}
              className="inline-flex h-9 w-full items-center justify-center gap-2 rounded-md bg-accent px-4 text-sm font-medium text-bg transition-opacity hover:opacity-90 disabled:opacity-60"
            >
              <Calculator aria-hidden className="size-4" />
              {result.status === "loading" ? "Calculating…" : "Show costs"}
            </button>
          </div>
        </div>
        {invalid && (
          <p id={`${id}-error`} role="alert" className="text-xs text-negative">
            {invalid}
          </p>
        )}
      </form>
      <div aria-live="polite">
        {result.status === "error" && (
          <div className="mt-4">
            <ErrorState title="The simulation failed" error={result.error} />
          </div>
        )}
        {result.status === "done" && <SimulationResult data={result.data} />}
      </div>
    </Panel>
  );
}

function SimulationResult({ data }: { data: CostSimulationView }) {
  const { route, pair } = data;
  const complete = route.total_costs !== null;
  return (
    <div className="mt-5 space-y-4 border-t border-border pt-4">
      <dl className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label={`Payment (${pair.fiat})`} value={formatDecimal(data.fiat_paid)} />
        <Stat
          label={`Total costs (${pair.fiat})`}
          value={complete ? formatDecimal(route.total_costs) : "incomplete"}
          hint={complete ? "all charges verified" : "no total until every charge is verified"}
        />
        <Stat
          label={`Safety buffers (${pair.fiat})`}
          value={route.total_buffers !== null ? formatDecimal(route.total_buffers) : "—"}
          hint="your assumptions, not charges"
        />
        <Stat
          label="Settlement"
          value={<span className="font-sans">{route.outcome ? OUTCOME[route.outcome] : "No route stated"}</span>}
        />
      </dl>
      {route.blockers.length > 0 && (
        <div className="rounded-md border border-warning/40 bg-warning-muted px-3 py-2 text-xs text-fg-muted">
          <p className="font-medium text-warning">What is missing</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-4">
            {route.blockers.map((blocker) => (
              <li key={`${blocker.code}:${blocker.subject}`}>{blocker.message}</li>
            ))}
          </ul>
        </div>
      )}
      {route.charges.length > 0 ? (
        <ChargeTable title="Steps of this route" charges={route.charges} />
      ) : (
        <ChargeTable
          title="Every recorded tariff on its own (not a route, do not add these up)"
          charges={data.tariffs}
        />
      )}
    </div>
  );
}

function ChargeTable({ title, charges }: { title: string; charges: SimulatedCharge[] }) {
  if (charges.length === 0) {
    return <p className="text-xs text-fg-muted">No tariff is recorded yet, so nothing can be priced.</p>;
  }
  return (
    <div {...scrollRegion(title)}>
      <table className="w-full min-w-[34rem] text-xs">
        <caption className="pb-2 text-left text-[11px] font-medium uppercase tracking-wider text-fg-subtle">
          {title}
        </caption>
        <thead>
          <tr className="border-b border-border text-left text-fg-subtle">
            <th scope="col" className="py-2 pr-3 font-medium">Charge</th>
            <th scope="col" className="py-2 pr-3 text-right font-medium">On</th>
            <th scope="col" className="py-2 pr-3 text-right font-medium">Costs</th>
            <th scope="col" className="py-2 font-medium">Evidence</th>
          </tr>
        </thead>
        <tbody>
          {charges.map((charge, index) => (
            <tr key={`${charge.tariff_key}:${index}`} className="border-b border-border/50 last:border-0">
              <th scope="row" className="py-1.5 pr-3 text-left font-normal text-fg-muted">
                {charge.where}
              </th>
              <td className="figure py-1.5 pr-3 text-right text-fg-muted">
                {formatDecimal(charge.basis)} {charge.basis_currency}
              </td>
              <td className={`figure py-1.5 pr-3 text-right ${charge.charge === null ? "text-warning" : "text-fg"}`}>
                {charge.charge === null
                  ? "unknown"
                  : `${formatDecimal(charge.charge)} ${charge.charge_currency}`}
              </td>
              <td className="py-1.5">
                <Badge tone={charge.verified ? "positive" : "warning"}>
                  {charge.verified ? "Verified" : "Not verified"}
                </Badge>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
