import { describe, expect, it } from "vitest";

import { formatDecimal, formatRatioAsPercent, plainDecimal } from "@/lib/format";

describe("formatDecimal (string math, never floats)", () => {
  it.each([
    ["4313.00", { minFractionDigits: 2, maxFractionDigits: 2 }, "4,313.00"],
    ["4005.000000000000000000", { minFractionDigits: 2, maxFractionDigits: 2 }, "4,005.00"],
    ["156.540000000000000000", { maxFractionDigits: 2 }, "156.54"],
    ["1234567.5", {}, "1,234,567.5"],
    ["0.005", { maxFractionDigits: 2 }, "0.01"],
    ["9.999", { maxFractionDigits: 2 }, "10"],
    ["999.995", { minFractionDigits: 2, maxFractionDigits: 2 }, "1,000.00"],
    ["-0.001", { maxFractionDigits: 2 }, "0"],
    ["0.1", { maxFractionDigits: 18 }, "0.1"],
    ["12345678901234567890.123456789012345678", { maxFractionDigits: 18 }, "12,345,678,901,234,567,890.123456789012345678"],
  ])("%s -> %s", (value, options, expected) => {
    expect(formatDecimal(value, options)).toBe(expected);
  });

  it("passes unknown formats through and renders missing values as a dash", () => {
    expect(formatDecimal("NaN")).toBe("NaN");
    expect(formatDecimal(null)).toBe("—");
  });
});

describe("plainDecimal", () => {
  it.each([
    ["1.000E-7", "0.0000001000"],
    ["-2.5e-3", "-0.0025"],
    ["1E+3", "1000"],
    ["12.5E+1", "125"],
    ["0E-18", "0.000000000000000000"],
    ["0.978", "0.978"],
  ])("%s -> %s", (value, expected) => {
    expect(plainDecimal(value)).toBe(expected);
  });
});

describe("formatRatioAsPercent", () => {
  it.each([
    ["0.978", "97.8 %"],
    ["0.99782844", "99.8 %"],
    ["1", "100.0 %"],
    ["0", "0.0 %"],
    ["0.0005", "0.1 %"],
    ["1.000E-7", "0.0 %"],
  ])("%s -> %s", (value, expected) => {
    expect(formatRatioAsPercent(value)).toBe(expected);
  });

  it("handles missing values", () => {
    expect(formatRatioAsPercent(null)).toBe("—");
  });

  it.each([
    ["-0.0022988506", "-0.23 %"], // buy 4350, sell 4340: a negative gross spread
    ["0.0022988506", "0.23 %"],
    ["-0.00001", "0.00 %"], // rounds to zero: no sign
    ["-1.5E-3", "-0.15 %"],
  ])("keeps the sign of a signed ratio: %s -> %s", (value, expected) => {
    expect(formatRatioAsPercent(value, 2)).toBe(expected);
  });
});
