import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";

import { describe, expect, it } from "vitest";

import { chartTime, plotCoordinate, seriesPoints } from "@/lib/charts/adapter";
import { compareDecimal, isPositiveDecimal } from "@/lib/decimal";

describe("compareDecimal", () => {
  it("orders decimal strings exactly, without floats", () => {
    expect(compareDecimal("4313.00", "4313")).toBe(0);
    expect(compareDecimal("10", "9.999999999999999999")).toBe(1);
    expect(compareDecimal("0.1", "0.10000000000000000001")).toBe(-1);
    expect(compareDecimal("-5", "-4.5")).toBe(-1);
    expect(compareDecimal("-0.00", "0")).toBe(0);
    expect(compareDecimal("1.000E-7", "0.0000001")).toBe(0);
    // Values that floats cannot tell apart.
    expect(compareDecimal("9007199254740993", "9007199254740992")).toBe(1);
  });

  it("sorts missing values last and recognises positives", () => {
    expect(["2", null, "1"].sort(compareDecimal)).toEqual(["1", "2", null]);
    expect(isPositiveDecimal("0.01")).toBe(true);
    expect(isPositiveDecimal("0")).toBe(false);
    expect(isPositiveDecimal("-1")).toBe(false);
    expect(isPositiveDecimal(null)).toBe(false);
    expect(isPositiveDecimal("n/a")).toBe(false);
  });
});

describe("chart adapter", () => {
  it("turns missing values into gaps, never into zero or a joined line", () => {
    const items = [
      { at: "2026-12-20T10:00:00Z", v: "4313.00000000" },
      { at: "2026-12-20T10:05:00Z", v: null },
      { at: "2026-12-20T10:10:00Z", v: "1.000E-7" },
      { at: "2026-12-20T10:10:00Z", v: "1" }, // duplicate time: dropped, times stay ascending
      { at: "not a date", v: "5" },
    ];
    expect(seriesPoints(items, (i) => i.at, (i) => i.v)).toEqual([
      { time: chartTime("2026-12-20T10:00:00Z"), value: 4313 },
      { time: chartTime("2026-12-20T10:05:00Z") },
      { time: chartTime("2026-12-20T10:10:00Z"), value: 1e-7 },
    ]);
    expect(plotCoordinate("abc")).toBeUndefined();
    expect(chartTime("2026-12-20T10:00:00Z")).toBe(1797760800);
  });

  it("colours only plotted points", () => {
    const points = seriesPoints(
      [{ v: "-1" }, { v: null }].map((x, i) => ({ ...x, at: `2026-12-20T10:0${i}:00Z` })),
      (i) => i.at,
      (i) => i.v,
      () => "#ef4444",
    );
    expect(points[0].color).toBe("#ef4444");
    expect(points[1]).not.toHaveProperty("color");
  });
});

describe("no floating point in financial code", () => {
  const root = join(__dirname, "..");
  const allowed = new Set([
    "lib/charts/adapter.ts", // plotting coordinates only (documented there and in ADR 0013)
    "lib/format.ts", // digit-by-digit string arithmetic (single digits and exponents)
  ]);
  const files = (dir: string): string[] =>
    readdirSync(dir).flatMap((name) => {
      const path = join(dir, name);
      return statSync(path).isDirectory() ? files(path) : /\.(ts|tsx)$/.test(name) ? [path] : [];
    });

  it("parses decimals with string math everywhere except the chart adapter", () => {
    const offenders = ["app", "components", "features", "hooks", "lib"]
      .flatMap((dir) => files(join(root, dir)))
      .map((path) => relative(root, path).replaceAll("\\", "/"))
      .filter((path) => !allowed.has(path))
      .filter((path) =>
        /\bparseFloat\(|\bNumber\(|\.toFixed\(|\bparseInt\(/.test(readFileSync(join(root, path), "utf8")),
      );
    expect(offenders).toEqual([]);
  });
});
