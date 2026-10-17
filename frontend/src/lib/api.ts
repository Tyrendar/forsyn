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

export type Timeframe = "1h" | "4h" | "1d";

export interface MarketVenue {
  code: string;
  name: string;
  note: string;
  enabled: boolean;
  instruments: number;
}

export interface VenueCheck {
  code: string;
  ok: boolean;
  latency_ms: number;
  error_kind: string | null;
  error: string | null;
}

export interface SyncResult {
  venue: string;
  total: number;
  created: number;
  updated: number;
  deactivated: number;
}

export interface FetchReport {
  status: "ok" | "partial" | "error";
  source: string;
  received: number;
  stored: number;
  incomplete_dropped: number;
  invalid: string[];
  duplicates: number;
  error_kind: string | null;
  error: string | null;
}

export interface BarPoint {
  t: number;
  o: number;
  h: number;
  l: number;
  c: number;
  v: number | null;
}

export interface BarSeries {
  instrument_id: number;
  timeframe: Timeframe;
  sources: string[];
  bars: BarPoint[];
  last_bar_open: string | null;
  last_retrieved_at: string | null;
  freshness: "fresh" | "stale" | "missing";
  bars_behind: number;
  gaps: { after: string; missing: number }[];
  last_fetch: { status: string; finished_at: string | null; error: string | null } | null;
  note: string;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(
  method: "GET" | "POST",
  path: string,
  params?: Record<string, string | undefined>,
  okStatuses: number[] = [],
): Promise<T> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params ?? {})) if (v) qs.set(k, v);
  const url = `/api${path}${qs.size ? `?${qs}` : ""}`;
  const res = await fetch(url, { method, headers: { Accept: "application/json" } });
  // Some endpoints return a meaningful body with an error status (e.g. degraded health).
  if (!res.ok && !okStatuses.includes(res.status)) {
    const body = await res.json().catch(() => null);
    const detail = typeof body?.detail === "string" ? body.detail : res.statusText;
    throw new ApiError(res.status, `${detail} (HTTP ${res.status})`);
  }
  return res.json() as Promise<T>;
}

const get = <T>(path: string, params?: Record<string, string | undefined>) =>
  request<T>("GET", path, params);

export const api = {
  health: () => request<Health>("GET", "/health", undefined, [503]),
  instruments: (q?: string, assetClass?: AssetClass) =>
    get<Page<Instrument>>("/instruments", { q: q || undefined, asset_class: assetClass }),
  instrument: (id: number) => get<Instrument>(`/instruments/${id}`),
  bars: (id: number, timeframe: Timeframe) =>
    get<BarSeries>(`/instruments/${id}/bars`, { timeframe }),
  // A failed fetch still returns its report (HTTP 502), which the UI shows.
  refreshBars: (id: number, timeframe: Timeframe) =>
    request<FetchReport>("POST", `/instruments/${id}/bars/refresh`, { timeframe }, [502]),
  marketVenues: () => get<MarketVenue[]>("/marketdata/venues"),
  checkVenue: (code: string) => request<VenueCheck>("POST", `/marketdata/venues/${code}/check`),
  syncVenue: (code: string) => request<SyncResult>("POST", `/marketdata/venues/${code}/sync`),
};

export const fmtUtc = (iso: string | null) =>
  iso ? `${iso.slice(0, 16).replace("T", " ")} UTC` : "—";
