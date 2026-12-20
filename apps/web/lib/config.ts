/**
 * Public (browser-visible) configuration. Only NEXT_PUBLIC_* values are allowed here, and they
 * are inlined at build time. Never put secrets in NEXT_PUBLIC_* variables.
 */
export const publicConfig = {
  appName: process.env.NEXT_PUBLIC_APP_NAME ?? "Wilsoft Quant",
  apiBaseUrl: (process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000/api/v1").replace(
    /\/+$/,
    "",
  ),
  defaultFiat: process.env.NEXT_PUBLIC_DEFAULT_FIAT ?? "UGX",
  defaultAsset: process.env.NEXT_PUBLIC_DEFAULT_ASSET ?? "USDT",
} as const;

/** Origin of the API (the infrastructure probes /health and /ready live at the root). */
export function apiOrigin(apiBaseUrl: string = publicConfig.apiBaseUrl): string {
  try {
    return new URL(apiBaseUrl).origin;
  } catch {
    return apiBaseUrl;
  }
}
