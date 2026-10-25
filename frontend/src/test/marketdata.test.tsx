import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import type {
  BarSeries,
  Capabilities,
  FetchReport,
  FindingOut,
  Instrument,
  MarketVenue,
  Mtf,
  Technical,
} from "@/lib/api";
import { mockFetch, renderWithProviders } from "./utils";

// Canvas charts don't render in jsdom; assert on the bars handed to the chart instead.
vi.mock("@/components/PriceChart", () => ({
  PriceChart: ({ bars }: { bars: { c: number }[] }) => (
    <div data-testid="price-chart">
      {bars.length} bars, first close {bars[0]?.c}
    </div>
  ),
}));

const healthy = { status: "ok", version: "0.1.0", time: "", components: {} };

// All values below are SYNTHETIC test fixtures, not market data.
const inst: Instrument = {
  id: 7,
  venue: { id: 1, code: "kucoin", name: "KuCoin", country: null, timezone: "UTC" },
  external_id: "BTC-USDT",
  symbol: "BTC/USDT",
  name: "BTC/USDT spot",
  name_fa: null,
  asset_class: "crypto",
  instrument_type: "spot",
  base_currency: "BTC",
  quote_currency: "USDT",
  is_active: true,
  updated_at: "2026-01-01T00:00:00Z",
};

const series = (over: Partial<BarSeries> = {}): BarSeries => ({
  instrument_id: 7,
  timeframe: "1d",
  sources: ["kucoin"],
  bars: [
    { t: 1_760_000_000, o: 1, h: 2, l: 0.5, c: 1.5, v: 10 },
    { t: 1_760_086_400, o: 1.5, h: 2, l: 1, c: 1.8, v: null },
  ],
  last_bar_open: "2026-10-16T00:00:00Z",
  last_retrieved_at: "2026-10-17T09:00:00Z",
  freshness: "fresh",
  bars_behind: 0,
  gaps: [],
  last_fetch: { status: "ok", finished_at: "2026-10-17T09:00:00Z", error: null },
  note: "Closed bars only.",
  gap_basis: "continuous",
  adjusted: false,
  adjustments: [],
  notes: [],
  ...over,
});

const cryptoCaps: Capabilities = {
  timeframes: ["1h", "4h", "1d"],
  calendar: null,
  adjustable: false,
  adjustment: null,
  disclosures: false,
  price_unit: "USDT",
  exchange: null,
  notes: [],
};

function routes(bars: BarSeries, refresh: [number, FetchReport] | null = null) {
  return mockFetch((url) => {
    if (url.startsWith("/api/health")) return [200, healthy];
    if (url.includes("/analysis/")) return [404, { detail: "Not found" }];
    if (url.endsWith("/capabilities")) return [200, cryptoCaps];
    if (url.includes("/bars/refresh") && refresh) return refresh;
    if (url.includes("/bars")) return [200, bars];
    if (url.startsWith("/api/instruments/7")) return [200, inst];
    return [404, { detail: "Not found" }];
  });
}

describe("Instrument detail page", () => {
  it("renders the chart with freshness and source labels", async () => {
    routes(series());
    renderWithProviders(<App />, "/instruments/7");
    expect(await screen.findByTestId("price-chart")).toHaveTextContent("2 bars");
    expect(screen.getByText(/source kucoin/)).toBeInTheDocument();
    expect(screen.getByText("2026-10-16")).toBeInTheDocument(); // daily bars show the date
    // crypto: no adjustment / rial toggles, no disclosures
    expect(screen.queryByRole("tablist", { name: "Price unit" })).toBeNull();
    expect(screen.queryByText(/Disclosures/)).toBeNull();
  });

  it("warns about stale data, gaps and last fetch errors", async () => {
    routes(
      series({
        freshness: "stale",
        bars_behind: 3,
        gaps: [{ after: "2026-10-01T00:00:00Z", missing: 2 }],
        last_fetch: { status: "error", finished_at: null, error: "unreachable" },
      }),
    );
    renderWithProviders(<App />, "/instruments/7");
    expect(await screen.findByText("Stale: 3 closed bar(s) not fetched")).toBeInTheDocument();
    expect(screen.getByText(/2 bar\(s\) missing in 1 gap/)).toBeInTheDocument();
    expect(screen.getByText(/Last fetch error: unreachable/)).toBeInTheDocument();
  });

  it("shows an empty state and reports a failed fetch honestly", async () => {
    const report: FetchReport = {
      status: "error", source: "kucoin", received: 0, stored: 0, incomplete_dropped: 0,
      invalid: [], duplicates: 0, no_trade: 0, corporate_actions: 0, error_kind: "unreachable", error: "ExchangeNotAvailable: 403",
    };
    const fetchMock = routes(series({ bars: [], freshness: "missing", sources: [] }), [502, report]);
    renderWithProviders(<App />, "/instruments/7");
    expect(await screen.findByText(/No 1d bars stored yet/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Fetch latest" }));
    expect(
      await screen.findByText("Fetch failed (unreachable): ExchangeNotAvailable: 403"),
    ).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([u]) => String(u) === "/api/instruments/7/bars/refresh?timeframe=1d")).toBe(true);
  });

  it("requests the selected timeframe", async () => {
    const fetchMock = routes(series());
    renderWithProviders(<App />, "/instruments/7");
    await userEvent.click(await screen.findByRole("tab", { name: "4h" }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.map(([u]) => String(u))).toContain(
        "/api/instruments/7/bars?timeframe=4h",
      ),
    );
  });
});

describe("Iranian instrument page", () => {
  const foolad: Instrument = {
    ...inst,
    id: 9,
    venue: { id: 2, code: "TSE", name: "Tehran Stock Exchange", country: "IR", timezone: "Asia/Tehran" },
    external_id: "111",
    symbol: "فولاد",
    name: "فولاد مبارکه اصفهان",
    name_fa: "فولاد مبارکه اصفهان",
    asset_class: "equity",
    instrument_type: "stock",
    base_currency: null,
    quote_currency: "IRR",
    isin: "IRO1FOLD0001",
  };
  const caps: Capabilities = {
    timeframes: ["1d"],
    calendar: "XTEH",
    adjustable: true,
    adjustment: "inferred",
    disclosures: true,
    price_unit: "IRR",
    exchange: null,
    notes: ["Days without trades are not stored."],
  };
  const iranSeries = series({
    sources: ["tsetmc"],
    bars: [{ t: 1_791_590_400, o: 4500, h: 4600, l: 4400, c: 4540, v: 10, oc: 4530 }],
    last_bar_open: "2026-10-14T00:00:00Z",
    gap_basis: "calendar",
    gaps: [{ after: "2026-10-05T00:00:00Z", missing: 2 }],
    adjustments: [
      { date: "2026-08-08T00:00:00Z", factor: 0.7589, prev_close: 3359, ref_price: 2549,
        explained_by: ["price_adjustment 2026-08-03", "share_change 2026-03-30"],
        missing_sessions: 100, applied: true, status: "explained" },
      { date: "2025-07-30T00:00:00Z", factor: 0.97, prev_close: 3047, ref_price: 2956,
        explained_by: [], missing_sessions: 1, applied: false, status: "data_gap" },
    ],
  });

  function iranRoutes() {
    return mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.includes("/analysis/")) return [404, { detail: "Not found" }];
    if (url.includes("/analysis/")) return [404, { detail: "Not found" }];
      if (url.endsWith("/capabilities")) return [200, caps];
      if (url.includes("/disclosures"))
        return [200, { source: "codal.ir", note: "n", items: [{
          tracing_no: 1, symbol: "فولاد", company_name: "فولاد مبارکه", title: "گزارش فعالیت ماهانه",
          letter_code: "ن-30", published_at: "2026-09-29T15:25:34Z",
          published_at_jalali: "1405/07/07 18:55:34", url: "https://www.codal.ir/Reports/Decision.aspx?x=1",
          excel_url: null, retrieved_at: "2026-10-17T10:00:00Z" }] }];
      if (url.includes("/bars")) return [200, iranSeries];
      if (url.startsWith("/api/instruments/9")) return [200, foolad];
      return [404, { detail: "Not found" }];
    });
  }

  it("renders RTL Persian header, Jalali dates, calendar gaps and explained adjustments", async () => {
    const fetchMock = iranRoutes();
    renderWithProviders(<App />, "/instruments/9");
    const heading = await screen.findByRole("heading", { name: "فولاد" });
    expect(heading.closest("[dir]")).toHaveAttribute("dir", "rtl");
    expect(await screen.findByText(/1405\/07\/22 \(2026-10-14\)/)).toBeInTheDocument();
    expect(screen.getByText(/2 trading day\(s\) without a stored bar/)).toBeInTheDocument();
    expect(screen.getByText(/price_adjustment 2026-08-03, share_change 2026-03-30/)).toBeInTheDocument();
    expect(screen.getByText(/1 session\(s\) missing in between/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Re-fetch all" })).toBeInTheDocument();
    // adjusted prices are the default for adjustable venues; only daily bars are offered
    expect(fetchMock.mock.calls.map(([u]) => String(u))).toContain(
      "/api/instruments/9/bars?timeframe=1d&adjusted=true",
    );
    expect(screen.queryByRole("tablist", { name: "Timeframe" })).toBeNull();
  });

  it("switches to unadjusted prices and converts rials to tomans for display", async () => {
    const fetchMock = iranRoutes();
    renderWithProviders(<App />, "/instruments/9");
    expect(await screen.findByTestId("price-chart")).toHaveTextContent("first close 4540");
    await userEvent.click(screen.getByRole("tab", { name: "Toman" }));
    expect(screen.getByTestId("price-chart")).toHaveTextContent("first close 454");
    expect(screen.getByText(/tomans \(IRR ÷ 10\)/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: "Unadjusted" }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.map(([u]) => String(u))).toContain(
        "/api/instruments/9/bars?timeframe=1d",
      ),
    );
  });

  it("lists Codal disclosures right-to-left with links to codal.ir", async () => {
    iranRoutes();
    renderWithProviders(<App />, "/instruments/9");
    const link = await screen.findByRole("link", { name: "گزارش فعالیت ماهانه" });
    expect(link).toHaveAttribute("href", "https://www.codal.ir/Reports/Decision.aspx?x=1");
    expect(link.closest("ul")).toHaveAttribute("dir", "rtl");
    expect(screen.getByText("1405/07/07 18:55:34")).toBeInTheDocument();
  });
});

describe("Technical analysis panel", () => {
  const technical: Technical = {
    instrument_id: 7, timeframe: "1d", adjusted: false, as_of: "2026-10-16T00:00:00+00:00",
    bars_used: 900, freshness: "fresh", last_close: 1.8, source_notes: [],
    warnings: ["Only 900 bars: SMA200 and long-horizon context are unavailable."],
    indicators: [{ name: "RSI", params: "14 (Wilder)", value: 61.2, unit: "" },
                 { name: "SMA", params: "200", value: null, unit: "" }],
    trend: { label: "uptrend", strength: "strong", evidence: ["close 1.8 is above SMA50 1.5"] },
    momentum: { label: "positive", strength: null, evidence: ["RSI(14) 61.2"] },
    volatility: { atr14: 0.1, atr_pct: 5.5, realized_vol_20: 0.4, annualized: true, periods_per_year: 365 },
    volume: { available: true, relative_volume_20: 1.3 },
    levels: [{ price: 1.6, kind: "support", touches: 3, last_touch: "2026-10-01T00:00:00+00:00", distance_pct: -11.1 }],
    breakouts: [{ ts: "2026-10-10T00:00:00+00:00", direction: "up", level: 1.7, status: "failed", bars_since: 4 }],
    relative_strength: { benchmark: "SPY", excess_return_pct: { "20": 2.5, "60": null } },
    liquidity: { avg_traded_value_20: 1000, currency: "USDT", note: "n" },
    overlays: { sma20: [{ t: 1_760_000_000, v: 1.2 }], rsi14: [{ t: 1_760_000_000, v: 61 }] },
  };
  const mtf: Mtf = { agreement: "aligned: uptrend", timeframes: [
    { timeframe: "1d", trend: technical.trend, bars: 900, freshness: "fresh" }] };

  it("shows conclusions, warnings, levels and breakouts; evidence on demand", async () => {
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.endsWith("/capabilities")) return [200, cryptoCaps];
      if (url.includes("/analysis/technical")) return [200, technical];
      if (url.includes("/analysis/mtf")) return [200, mtf];
      if (url.includes("/bars")) return [200, series()];
      if (url.startsWith("/api/instruments/7")) return [200, inst];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/instruments/7");
    expect(await screen.findByText("Technical analysis (1d)")).toBeInTheDocument();
    expect(screen.getByText("aligned: uptrend")).toBeInTheDocument();
    expect(screen.getByText(/SMA200 and long-horizon context are unavailable/)).toBeInTheDocument();
    expect(screen.getByText(/support 1.6 \(-11.1%, 3 touches\)/)).toBeInTheDocument();
    expect(screen.getByText("failed")).toBeInTheDocument();
    expect(screen.getByText(/vs SPY: 20b \+2.5pp · 60b —/)).toBeInTheDocument();
    expect(screen.getByText("n/a (insufficient history)")).toBeInTheDocument();
    expect(screen.getByText("calculated, not predicted", { exact: false })).toBeInTheDocument();
  });

  it("shows the data-quality state and weekly rows built from completed daily bars", async () => {
    const t: Technical = {
      ...technical,
      data_quality: {
        state: "degraded", bars: 900,
        issues: [
          { code: "stale", severity: "degrade", message: "data is 2 expected bar(s) behind", count: 0, examples: [] },
          { code: "reference_quotes", severity: "info", message: "reference quotes, not executable prices", count: 0, examples: [] },
        ],
      },
    };
    const m: Mtf = { ...mtf, timeframes: [...mtf.timeframes,
      { timeframe: "1w", derived_from: "1d", trend: technical.trend, bars: 120, freshness: "fresh" }] };
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.endsWith("/capabilities")) return [200, cryptoCaps];
      if (url.includes("/analysis/technical")) return [200, t];
      if (url.includes("/analysis/mtf")) return [200, m];
      if (url.includes("/bars")) return [200, series()];
      if (url.startsWith("/api/instruments/7")) return [200, inst];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/instruments/7");
    expect(await screen.findByText("degraded")).toBeInTheDocument();
    expect(screen.getByText(/data is 2 expected bar\(s\) behind/)).toBeInTheDocument();
    expect(screen.getByText("notes (1)")).toBeInTheDocument();
    expect(screen.getByText(/1w: uptrend \(120 bars\s*, from completed 1d bars\)/)).toBeInTheDocument();
  });

  it("shows regime, structure, zones and timeframe conflicts", async () => {
    const zone = {
      low: 1.55, high: 1.62, mid: 1.585, side: "support" as const, distance_atr: -2.1,
      distance_pct: -11.9, sources: ["swing low 2026-09-01", "previous month low"],
      families: ["prior period", "swing structure"], independent_families: 2, dynamic: false,
      invalidation: "a close below 1.55", touches: 4, last_touch: null, reaction_atr_mean: 1.4,
      reactions_measured: 3, breaks_up: 1, breaks_down: 0, retests_held: 1, retests_failed: 1,
    };
    const t: Technical = {
      ...technical,
      regime: {
        trend: "weak up", volatility: "compression", serial_dependence: "no significant autocorrelation",
        volatility_clustering: false, noise: false, liquidity: "no illiquidity flags",
        transition: { from: "range", to: "weak up", last_change: "2026-10-10T00:00:00+00:00" },
        features: {}, note: "Rule labels",
      },
      structure: {
        pivot_k: 5, state: "bullish (higher high and higher low)", bias_from_breaks: "bullish",
        swings: [], rule: "r",
        provisional: [{ ts: "2026-10-15T00:00:00+00:00", kind: "high", price: 1.9, status: "provisional", confirmed_at: null, label: null }],
        breaks: [{ ts: "2026-10-02T00:00:00+00:00", event: "CHOCH", direction: "up", level: 1.7 }],
      },
      zones: [zone],
      indicator_library: [{ name: "Aroon up", params: "25", family: "trend_strength", warmup: 26, value: null, unit: "" }],
    };
    const m: Mtf = {
      ...mtf,
      alignment: { directions: { "1h": "down", "1d": "up" }, dominant: { timeframe: "1d", direction: "up" },
                   countertrend: ["1h"], conflicts: ["1d: trend up but last structure break bearish"] },
    };
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.endsWith("/capabilities")) return [200, cryptoCaps];
      if (url.includes("/analysis/technical")) return [200, t];
      if (url.includes("/analysis/mtf")) return [200, m];
      if (url.includes("/bars")) return [200, series()];
      if (url.startsWith("/api/instruments/7")) return [200, inst];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/instruments/7");
    expect(await screen.findByText("weak up · volatility compression")).toBeInTheDocument();
    expect(screen.getByText(/changed from range on 2026-10-10/)).toBeInTheDocument();
    expect(screen.getByText("bullish (higher high and higher low)")).toBeInTheDocument();
    expect(screen.getByText(/last CHOCH up through 1.7 \(2026-10-02\) · provisional high 1.9 \(unconfirmed\)/)).toBeInTheDocument();
    expect(screen.getByText(/support 1.55–1.62 \(-2.1 ATR\) · 2 families · 4 touches · retests 1\/2 held/)).toBeInTheDocument();
    expect(screen.getByText("countertrend vs 1d: 1h")).toBeInTheDocument();
    expect(screen.getByText("1d: trend up but last structure break bearish")).toBeInTheDocument();
    expect(screen.getByText("n/a (needs 26 bars or data)")).toBeInTheDocument();
  });

  it("shows VWAP, the estimated profile and tradability, including unavailable parts", async () => {
    const t: Technical = {
      ...technical,
      vwap: {
        availability: "available", price_basis: "typical price (approximation)",
        lines: [{ anchor: "week to date", available: true, vwap: 1.75, position: "above",
                  events: [{ ts: "2026-10-15T00:00:00+00:00", event: "reclaim" }] }],
      },
      volume_profile: {
        availability: "available", coarse: true, acceptance_vs_prior: "inside value",
        profiles: [{ profile: "prior week", poc: 1.7, val: 1.6, vah: 1.8, developing: false, bars: 7 },
                   { profile: "week to date", poc: 1.79, val: 1.7, vah: 1.85, developing: true, bars: 3 }],
      },
      tradability: {
        currency: "USDT", tradable: null, blocking_reasons: [], capacity_per_bar: null,
        gaps: { share_ge_threshold: 0.1, threshold_atr: 0.5, max_atr: 1.2 }, unavailable: { spread: "x" },
      },
    };
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.endsWith("/capabilities")) return [200, cryptoCaps];
      if (url.includes("/analysis/technical")) return [200, t];
      if (url.includes("/analysis/mtf")) return [200, mtf];
      if (url.includes("/bars")) return [200, series()];
      if (url.startsWith("/api/instruments/7")) return [200, inst];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/instruments/7");
    expect(await screen.findByText("VWAP (typical price (approximation))")).toBeInTheDocument();
    expect(screen.getByText("week to date: 1.75 (above) · reclaim")).toBeInTheDocument();
    expect(screen.getByText("Volume profile (estimated from bars)")).toBeInTheDocument();
    expect(screen.getByText("prior week: POC 1.7 · VA 1.6–1.8")).toBeInTheDocument();
    expect(screen.queryByText(/week to date: POC/)).not.toBeInTheDocument(); // developing hidden
    expect(screen.getByText("not assessable")).toBeInTheDocument();
    expect(screen.getByText(/gaps ≥0.5 ATR on 10% of bars · spread\/depth unavailable/)).toBeInTheDocument();
  });

  it("lists pattern findings with status and Fibonacci levels with confluence only", async () => {
    const f = (module: string, name: string, status: FindingOut["status"], direction: FindingOut["direction"]): FindingOut => ({
      module, name, kind: "rule", status, direction, detected_at: "2026-10-10T00:00:00+00:00",
      confirmed_at: status === "confirmed" ? "2026-10-12T00:00:00+00:00" : null, invalidation: "a close above 2",
    });
    const t: Technical = {
      ...technical,
      modules: [
        { module: "chart_patterns", availability: "available", reason: null,
          findings: [f("chart_patterns", "double top", "confirmed", "bearish")] },
        { module: "candles", availability: "available", reason: null,
          findings: [f("candles", "hammer", "failed", "bullish")] },
        { module: "divergence", availability: "available", reason: null, findings: [] },
        { module: "order_flow", availability: "unavailable", reason: "no order book", findings: [] },
      ],
      fibonacci: { legs: [
        { leg: "last leg", direction: "up", from: { price: 1.2 }, to: { price: 1.8 },
          levels: [{ kind: "retracement", ratio: 0.382, price: 1.57, confluence: ["SMA50"] },
                   { kind: "retracement", ratio: 0.5, price: 1.5, confluence: [] }] },
      ] },
    };
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.endsWith("/capabilities")) return [200, cryptoCaps];
      if (url.includes("/analysis/technical")) return [200, t];
      if (url.includes("/analysis/mtf")) return [200, mtf];
      if (url.includes("/bars")) return [200, series()];
      if (url.startsWith("/api/instruments/7")) return [200, inst];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/instruments/7");
    expect(await screen.findByText("Chart patterns (from confirmed swings; alternatives kept)")).toBeInTheDocument();
    expect(screen.getByText("double top")).toBeInTheDocument();
    expect(screen.getByText("2026-10-12")).toBeInTheDocument(); // confirmation date shown
    expect(screen.getByText("hammer").closest("li")).toHaveTextContent("hammer failed 2026-10-10");
    expect(screen.getByText("none detected")).toBeInTheDocument(); // divergence: explicit empty
    expect(screen.getByText(/last leg 1.2 → 1.8: r0.382 1.57 \(SMA50\)/)).toBeInTheDocument();
    expect(screen.queryByText(/r0.5 1.5/)).not.toBeInTheDocument(); // no confluence: not listed
  });

  it("shows Elliott summary, cycle stability, relative strength and unavailable breadth", async () => {
    const t: Technical = {
      ...technical,
      elliott: { availability: "available", summary: "3 viable candidate counts across degrees: no single definitive count" },
      cycles: {
        autocorrelation: { available: true, significant_lags: [1, 2], ljung_box_p: 0.01 },
        cycle: { dominant: { period: 21.5, fisher_p: 0.4 }, stable: false },
        seasonality: { weekday: { effects: [] }, month: { effects: [{ group: "March" }] } },
      },
      relative: { availability: "available", benchmark: "SPY", leadership: "laggard", beta: 1.2,
                  downside_beta: 1.4, cross_asset: "does not confirm" },
    };
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.endsWith("/capabilities")) return [200, cryptoCaps];
      if (url.includes("/analysis/technical")) return [200, t];
      if (url.includes("/analysis/mtf")) return [200, mtf];
      if (url.includes("/bars")) return [200, series()];
      if (url.startsWith("/api/instruments/7")) return [200, inst];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/instruments/7");
    expect(await screen.findByText(/no single definitive count/)).toBeInTheDocument();
    expect(screen.getByText(/lags: 1, 2 · period 21.5 bars \(not stable out of sample\) · seasonal effects: month March/)).toBeInTheDocument();
    expect(screen.getByText(/laggard vs SPY · beta 1.2 · downside beta 1.4 · does not confirm/)).toBeInTheDocument();
    expect(screen.getByText("market breadth: unavailable")).toBeInTheDocument();
  });

  it("shows setups with their validation label, the event study and group agreement", async () => {
    const setup = {
      module: "setups", name: "breakout long", kind: "rule", status: "provisional" as const,
      detected_at: "2026-10-20T00:00:00+00:00", confirmed_at: null, direction: "bullish" as const,
      invalidation: "a close back below the broken level", invalidation_price: 95,
      details: {
        family: "breakout", side: "long", entry_reference: 100, entry_zone: [99, 101],
        targets: [{ price: 110, method: "zone" }], reward_to_risk: 2, reward_to_risk_after_costs: 1.8,
        horizon_bars: 20, expires_in_bars: 2, supporting: ["momentum"], contradicting: [],
        validation: { label: "none", n: 40 }, notes: ["No fill is assumed"],
      },
    };
    const t: Technical = {
      ...technical,
      modules: [{ module: "setups", availability: "available", reason: null, findings: [setup] }],
      validation: {
        availability: "available", horizon_bars: 20, tests: 8, lookahead: { checked: true, identical: true },
        results: [
          { family: "breakout", direction: "long", label: "none", n: 40, net_mean: 0.012,
            net_mean_ci95: [-0.01, 0.03], win_rate: 0.55, win_rate_ci95: [0.4, 0.69], p_holm: 1 },
          { family: "breakout", direction: "short", label: "not_applicable", reason: "no shorting" },
        ],
      },
      confluence: {
        groups: [{ group: "trend", vote: "bullish", families: ["moving_average"] },
                 { group: "relative", vote: "unavailable", families: ["relative_strength"] }],
        bullish: 1, bearish: 0, neutral: 0, unavailable: 1, note: "",
      },
    };
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.endsWith("/capabilities")) return [200, cryptoCaps];
      if (url.includes("/analysis/technical")) return [200, t];
      if (url.includes("/analysis/mtf")) return [200, mtf];
      if (url.includes("/bars")) return [200, series()];
      if (url.startsWith("/api/instruments/7")) return [200, inst];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/instruments/7");
    const row = await screen.findByText(/R:R after costs 1.8 · validation/);
    expect(row).toHaveTextContent(/validation none · families for\/against 1\/0 · expires in 2 bars/);
    expect(screen.getByText(/Holm over 8 tests, look-ahead check passed/)).toBeInTheDocument();
    expect(screen.getByText("1.20% (-1.00%, 3.00%)")).toBeInTheDocument();
    expect(screen.getByText("not applicable")).toBeInTheDocument();
    expect(screen.getByText(/Agreement by family group/)).toBeInTheDocument();
  });

  it("contains a malformed analysis response instead of crashing the page", async () => {
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.endsWith("/capabilities")) return [200, cryptoCaps];
      if (url.includes("/analysis/")) return [200, { unexpected: true }];
      if (url.includes("/bars")) return [200, series()];
      if (url.startsWith("/api/instruments/7")) return [200, inst];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/instruments/7");
    await waitFor(() => expect(screen.getAllByRole("alert")).toHaveLength(2));
    const alerts = screen.getAllByRole("alert").map((a) => a.textContent);
    expect(alerts.some((t) => t?.startsWith("Technical analysis failed to render"))).toBe(true);
    expect(alerts.some((t) => t?.startsWith("Risk statistics failed to render"))).toBe(true);
    expect(screen.getByTestId("price-chart")).toBeInTheDocument();
  });
});

describe("Vendor instrument (Yahoo)", () => {
  it("shows source notes, exchange and unknown freshness honestly", async () => {
    const sap: Instrument = { ...inst, id: 11, symbol: "SAP.DE", name: "SAP SE", exchange: "XETRA",
      venue: { id: 3, code: "yahoo", name: "Yahoo Finance", country: null, timezone: "UTC" },
      asset_class: "equity", instrument_type: "stock", quote_currency: "EUR", base_currency: null };
    const caps: Capabilities = { timeframes: ["1h", "1d"], calendar: null, adjustable: true,
      adjustment: "dividends", disclosures: false, price_unit: "EUR", exchange: "XETRA",
      notes: ["Unofficial Yahoo Finance API: data may be delayed and the service can change."] };
    const s = series({ sources: ["yahoo"], freshness: "unknown", gap_basis: "none",
      notes: caps.notes, note: "Closed bars only. Freshness unknown: no trading calendar for this market." });
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.includes("/analysis/")) return [404, { detail: "Not found" }];
    if (url.includes("/analysis/")) return [404, { detail: "Not found" }];
      if (url.endsWith("/capabilities")) return [200, caps];
      if (url.includes("/bars")) return [200, s];
      if (url.startsWith("/api/instruments/11")) return [200, sap];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/instruments/11");
    expect(await screen.findByText("freshness unknown")).toBeInTheDocument();
    expect(screen.getByText(/Unofficial Yahoo Finance API/)).toBeInTheDocument();
    expect(screen.getByText(/\(XETRA\)/)).toBeInTheDocument();
    expect(screen.queryByRole("tablist", { name: "Price unit" })).toBeNull(); // EUR: no toman
    expect(screen.getByRole("tablist", { name: "Price adjustment" })).toBeInTheDocument();
  });
});

describe("Data sources page", () => {
  it("adds a Yahoo symbol and links to it", async () => {
    const fetchMock = mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.includes("/analysis/")) return [404, { detail: "Not found" }];
    if (url.includes("/analysis/")) return [404, { detail: "Not found" }];
      if (url.includes("/venues/yahoo/instruments"))
        return [200, { ...inst, id: 12, symbol: "MSFT", name: "Microsoft Corporation" }];
      return [200, [{ code: "yahoo", name: "Yahoo Finance", note: "n", enabled: true, instruments: 0 }]];
    });
    renderWithProviders(<App />, "/sources");
    await userEvent.type(await screen.findByLabelText("Add yahoo symbol"), "MSFT");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    const link = await screen.findByRole("link", { name: /Added MSFT/ });
    expect(link).toHaveAttribute("href", "/instruments/12");
    expect(fetchMock.mock.calls.map(([u]) => String(u))).toContain(
      "/api/marketdata/venues/yahoo/instruments?symbol=MSFT",
    );
  });

  const venues: MarketVenue[] = [
    { code: "kucoin", name: "KuCoin", note: "spot", enabled: true, instruments: 0 },
    { code: "gate", name: "Gate", note: "spot", enabled: false, instruments: 0 },
  ];

  it("checks reachability and shows the classified error", async () => {
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
      if (url.includes("/analysis/")) return [404, { detail: "Not found" }];
    if (url.includes("/analysis/")) return [404, { detail: "Not found" }];
      if (url.endsWith("/check"))
        return [200, { code: "kucoin", ok: false, latency_ms: 812, error_kind: "unreachable", error: "403" }];
      return [200, venues];
    });
    renderWithProviders(<App />, "/sources");
    const buttons = await screen.findAllByRole("button", { name: "Check reachability" });
    expect(buttons).toHaveLength(1); // disabled venues have no actions
    await userEvent.click(buttons[0]);
    expect(await screen.findByText("Not reachable (unreachable): 403")).toBeInTheDocument();
  });
});
