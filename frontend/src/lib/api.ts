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
  isin?: string | null;
  exchange?: string | null;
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
  calendar_days: number | null;
}

export interface Capabilities {
  timeframes: Timeframe[];
  calendar: string | null;
  adjustable: boolean;
  adjustment: "inferred" | "dividends" | null;
  disclosures: boolean;
  price_unit: string;
  exchange: string | null;
  notes: string[];
}

export interface FetchReport {
  status: "ok" | "partial" | "error";
  source: string;
  received: number;
  stored: number;
  incomplete_dropped: number;
  invalid: string[];
  duplicates: number;
  no_trade: number;
  corporate_actions: number;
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
  /** Exchange official close where it differs from the last trade `c` (TSETMC). */
  oc?: number | null;
  turnover?: number | null;
  trades?: number | null;
}

export interface Adjustment {
  date: string;
  factor: number;
  prev_close: number;
  ref_price: number;
  explained_by: string[];
  missing_sessions: number;
  applied: boolean;
  status: "explained" | "unexplained" | "data_gap";
}

export interface Disclosure {
  tracing_no: number;
  symbol: string;
  company_name: string;
  title: string;
  letter_code: string | null;
  published_at: string;
  published_at_jalali: string;
  url: string | null;
  excel_url: string | null;
  retrieved_at: string;
}

export interface BarSeries {
  instrument_id: number;
  timeframe: Timeframe;
  sources: string[];
  bars: BarPoint[];
  last_bar_open: string | null;
  last_retrieved_at: string | null;
  freshness: "fresh" | "stale" | "missing" | "unknown";
  bars_behind: number;
  gaps: { after: string; missing: number }[];
  gap_basis: "continuous" | "calendar" | "none";
  adjusted: boolean;
  adjustments: Adjustment[];
  last_fetch: {
    status: string;
    finished_at: string | null;
    error: string | null;
    received?: number;
    invalid_rejected?: number;
  } | null;
  note: string;
  notes: string[];
}

export interface Point {
  t: number;
  v: number;
}

export interface StateOut {
  label: string;
  strength: string | null;
  evidence: string[];
}

export interface Technical {
  instrument_id: number;
  timeframe: Timeframe;
  adjusted: boolean;
  as_of: string | null;
  bars_used: number;
  freshness: string;
  last_close?: number;
  source_notes: string[];
  warnings: string[];
  indicators: { name: string; params: string; value: number | null; unit: string }[];
  trend: StateOut | null;
  momentum: StateOut | null;
  volatility: {
    atr14: number | null;
    atr_pct: number | null;
    realized_vol_20: number | null;
    annualized: boolean;
    periods_per_year: number | null;
  } | null;
  volume: { available: boolean; reason?: string; relative_volume_20?: number | null } | null;
  levels: {
    price: number;
    kind: "support" | "resistance";
    touches: number;
    last_touch: string;
    distance_pct: number;
  }[];
  breakouts: { ts: string; direction: "up" | "down"; level: number; status: string; bars_since: number }[];
  relative_strength: {
    benchmark: string | null;
    reason?: string;
    excess_return_pct: Record<string, number | null>;
  } | null;
  liquidity: { avg_traded_value_20: number | null; currency: string; note: string } | null;
  overlays: Record<string, Point[]>;
}

export interface Mtf {
  agreement: string;
  timeframes: { timeframe: Timeframe; trend: StateOut | null; bars: number; freshness: string }[];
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
  technical: (id: number, timeframe: Timeframe, adjusted: boolean, window = 500) =>
    get<Technical>(`/instruments/${id}/analysis/technical`, {
      timeframe,
      adjusted: String(adjusted),
      window: String(window),
    }),
  mtf: (id: number) => get<Mtf>(`/instruments/${id}/analysis/mtf`),
  capabilities: (id: number) => get<Capabilities>(`/instruments/${id}/capabilities`),
  bars: (id: number, timeframe: Timeframe, adjusted = false) =>
    get<BarSeries>(`/instruments/${id}/bars`, {
      timeframe,
      adjusted: adjusted ? "true" : undefined,
    }),
  // A failed fetch still returns its report (HTTP 502), which the UI shows.
  refreshBars: (id: number, timeframe: Timeframe, full = false) =>
    request<FetchReport>(
      "POST",
      `/instruments/${id}/bars/refresh`,
      { timeframe, full: full ? "true" : undefined },
      [502],
    ),
  marketVenues: () => get<MarketVenue[]>("/marketdata/venues"),
  checkVenue: (code: string) => request<VenueCheck>("POST", `/marketdata/venues/${code}/check`),
  syncVenue: (code: string) => request<SyncResult>("POST", `/marketdata/venues/${code}/sync`),
  addInstrument: (code: string, symbol: string) =>
    request<Instrument>("POST", `/marketdata/venues/${code}/instruments`, { symbol }),
  checkCodal: () => request<VenueCheck>("POST", "/disclosures/check"),
  disclosures: (id: number) =>
    get<{ items: Disclosure[]; source: string; note: string }>(`/instruments/${id}/disclosures`),
  refreshDisclosures: (id: number, pages = 1) =>
    request<{ stored: number; total_at_source: number }>(
      "POST",
      `/instruments/${id}/disclosures/refresh`,
      { pages: String(pages) },
    ),
};

export const fmtUtc = (iso: string | null) =>
  iso ? `${iso.slice(0, 16).replace("T", " ")} UTC` : "—";
