import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import type { BarSeries, FetchReport, Instrument, MarketVenue } from "@/lib/api";
import { mockFetch, renderWithProviders } from "./utils";

// Canvas charts don't render in jsdom; assert on the bars handed to the chart instead.
vi.mock("@/components/PriceChart", () => ({
  PriceChart: ({ bars }: { bars: unknown[] }) => <div data-testid="price-chart">{bars.length} bars</div>,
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
  ...over,
});

function routes(bars: BarSeries, refresh: [number, FetchReport] | null = null) {
  return mockFetch((url) => {
    if (url.startsWith("/api/health")) return [200, healthy];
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
    expect(screen.getByText(/last closed bar 2026-10-16 00:00 UTC/)).toBeInTheDocument();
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
      invalid: [], duplicates: 0, error_kind: "unreachable", error: "ExchangeNotAvailable: 403",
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

describe("Data sources page", () => {
  const venues: MarketVenue[] = [
    { code: "kucoin", name: "KuCoin", note: "spot", enabled: true, instruments: 0 },
    { code: "gate", name: "Gate", note: "spot", enabled: false, instruments: 0 },
  ];

  it("checks reachability and shows the classified error", async () => {
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, healthy];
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
