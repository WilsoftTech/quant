import "@testing-library/jest-dom/vitest";

import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

// jsdom has no canvas: charts are replaced by a recorder (tests/mocks/lightweight-charts.ts).
vi.mock("lightweight-charts", () => import("./mocks/lightweight-charts"));

afterEach(async () => {
  cleanup();
  (await import("./mocks/lightweight-charts")).charts.length = 0;
  window.localStorage.clear();
});

// jsdom does not implement matchMedia; framer-motion queries prefers-reduced-motion.
if (!window.matchMedia) {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
}
