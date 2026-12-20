import { describe, expect, it, vi } from "vitest";

import { ApiError, createApiClient, requestJson } from "@/lib/api/client";
import { apiOrigin } from "@/lib/config";

import { readiness, stubFetch, systemInfo } from "./fixtures";

const BASE = "http://localhost:8000/api/v1";

describe("API client", () => {
  it("calls versioned endpoints under the base URL and probes at the origin", async () => {
    const calls: string[] = [];
    const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push(String(input));
      expect(init?.method).toBe("GET");
      expect(init?.credentials).toBe("omit");
      const body = String(input).endsWith("/ready") ? readiness : systemInfo();
      return new Response(JSON.stringify(body), { status: 200 });
    }) as unknown as typeof fetch;
    const client = createApiClient(BASE, fetchImpl);

    await client.systemInfo();
    await client.readiness();
    await client.providerHealth("mock/../x");

    expect(calls).toEqual([
      `${BASE}/system/info`,
      "http://localhost:8000/ready",
      `${BASE}/providers/mock%2F..%2Fx/health`,
    ]);
  });

  it("returns the parsed envelope", async () => {
    const client = createApiClient(BASE, stubFetch({ "/system/info": { body: systemInfo() } }));
    const response = await client.systemInfo();
    expect(response.data.data_mode).toBe("MOCK");
    expect(response.meta.request_id).toBe("req-test-1234");
  });

  it("accepts 503 from /ready as a valid not-ready report", async () => {
    const notReady = { ...readiness, status: "not_ready" };
    const client = createApiClient(BASE, stubFetch({ "/ready": { status: 503, body: notReady } }));
    await expect(client.readiness()).resolves.toMatchObject({ status: "not_ready" });
  });

  it("maps the backend error contract to ApiError", async () => {
    const body = {
      error: { code: "NOT_FOUND", message: "Unknown provider 'x'.", request_id: "req-9" },
    };
    const client = createApiClient(BASE, stubFetch({ "/providers/x/health": { status: 404, body } }));
    const error = await client.providerHealth("x").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ kind: "http", status: 404, code: "NOT_FOUND", requestId: "req-9" });
  });

  it("reports an unreachable backend as a network error", async () => {
    const client = createApiClient(BASE, stubFetch({}));
    await expect(client.systemInfo()).rejects.toMatchObject({ kind: "network" });
  });

  it("times out slow requests", async () => {
    const never = ((_: RequestInfo | URL, init?: RequestInit) =>
      new Promise((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      })) as typeof fetch;
    await expect(requestJson(`${BASE}/system/info`, { fetchImpl: never, timeoutMs: 20 })).rejects.toMatchObject({
      kind: "timeout",
    });
  });

  it("rejects non-JSON responses", async () => {
    const html = (async () => new Response("<html></html>", { status: 502 })) as unknown as typeof fetch;
    await expect(requestJson(`${BASE}/system/info`, { fetchImpl: html })).rejects.toMatchObject({
      kind: "invalid_response",
    });
  });

  it("derives the API origin", () => {
    expect(apiOrigin("https://api.example.com/api/v1")).toBe("https://api.example.com");
  });
});
