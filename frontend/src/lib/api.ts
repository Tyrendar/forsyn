/** Typed client for the Forsyn backend. All requests go through the same-origin /api proxy. */

export type AssetClass = "equity" | "etf" | "metal" | "forex" | "crypto" | "index";

export interface Venue {
  id: number;
  code: string;
  name: string;
  country: string | null;
  timezone: string;
}

export interface Instrument {
  id: number;
  venue: Venue;
  external_id: string;
  symbol: string;
  name: string;
  name_fa: string | null;
  asset_class: AssetClass;
  instrument_type: string;
  base_currency: string | null;
  quote_currency: string;
  is_active: boolean;
  updated_at: string;
}

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface Health {
  status: "ok" | "degraded";
  version: string;
  time: string;
  components: Record<string, { ok: boolean; detail: string | null }>;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function get<T>(path: string, params?: Record<string, string | undefined>): Promise<T> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params ?? {})) if (v) qs.set(k, v);
  const url = `/api${path}${qs.size ? `?${qs}` : ""}`;
  const res = await fetch(url, { headers: { Accept: "application/json" } });
  // Health returns a body with 503 when degraded; callers still want that body.
  if (!res.ok && !(res.status === 503 && path === "/health")) {
    const body = await res.json().catch(() => null);
    const detail = typeof body?.detail === "string" ? body.detail : res.statusText;
    throw new ApiError(res.status, `${detail} (HTTP ${res.status})`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => get<Health>("/health"),
  instruments: (q?: string, assetClass?: AssetClass) =>
    get<Page<Instrument>>("/instruments", { q: q || undefined, asset_class: assetClass }),
};
