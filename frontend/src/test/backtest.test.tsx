import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import type { Backtest, BtMetrics } from "@/lib/api";
import { mockFetch, renderWithProviders } from "./utils";

vi.mock("@/components/EquityChart", () => ({
  EquityChart: ({ points }: { points: unknown[] }) => <div data-testid="equity-chart">{points.length} points</div>,
}));

// SYNTHETIC fixtures.
const metrics = (over: Partial<BtMetrics> = {}): BtMetrics => ({
  total_return: 0.5, cagr: 0.08, volatility: 0.2,
  sharpe: { value: 0.4, std_error: 0.3, ci95: [-0.2, 1.0], n: 999 },
  mean_return_annualized_ci95: [-0.05, 0.2], max_drawdown: 0.3, longest_drawdown_days: 400,
  trades_closed: 12, trades_open: 0, win_rate: 0.5, payoff_ratio: 2, expectancy_per_trade: 0.03,
  profit_factor: 1.8, exposure: 0.6, turnover: 24, costs_paid: 0.05, blocked_executions: 0,
  bars: 1000, ...over,
});

const result: Backtest = {
  id: 5, instrument_id: 7, timeframe: "1d", strategy: "sma_cross",
  params: { fast: 20, slow: 50, mode: "long_only" },
  costs: { fee_bps: 10, spread_bps: 2, slippage_bps: 3, funding_bps_per_day: 0, sell_extra_bps: 0 },
  constraints: { allow_short: false, skip_locked: false }, adjusted: false,
  data_start: "2024-01-01T00:00:00+00:00", data_end: "2026-10-16T00:00:00+00:00", bars: 1000,
  code_version: "abc1234", created_at: "2026-10-17T12:00:00+00:00",
  metrics: metrics(), benchmark: metrics({ total_return: 0.9, trades_closed: 0, trades_open: 1,
    sharpe: { value: 0.7, std_error: 0.3, ci95: [0.1, 1.3], n: 999 } }),
  regimes: [{ regime: "bull (close > SMA200)", bars: 500, share: 0.5, mean_return_annualized: 0.2, sharpe: 1.1 }],
  walk_forward: {
    folds: [{ fold: 1, train: ["2024-01-01", "2024-06-01"], test: ["2024-06-02", "2024-12-01"],
              params: { fast: 10, slow: 50 }, in_sample_sharpe: 1.5, out_of_sample_sharpe: -0.3,
              out_of_sample_return: -0.04 }],
    out_of_sample: { bars: 800, total_return: 0.1, sharpe: { value: 0.2, std_error: 0.4, ci95: [-0.6, 1], n: 800 }, max_drawdown: 0.25 },
    mean_in_sample_sharpe: 1.5, param_stability: false,
  },
  trades: [{ side: "long", entry_ts: "2025-01-02T00:00:00+00:00", entry_price: 100, exit_ts: null,
             exit_price: null, net_return: 0.05, bars: 10 }],
  equity: [{ t: 1, strategy: 1, benchmark: 1 }, { t: 2, strategy: 1.5, benchmark: 1.9 }],
  warnings: ["Costs are assumptions (fees, spread, slippage, funding); verify them for your account and venue.",
             "The Sharpe ratio's 95% interval includes zero: no evidence of an edge."],
  notes: ["Spot: taker fee ~0.10%."], periods_per_year: 365,
};

const inst = { id: 7, venue: { id: 1, code: "kucoin", name: "KuCoin", country: null, timezone: "UTC" },
  external_id: "BTC-USDT", symbol: "BTC/USDT", name: "BTC/USDT spot", name_fa: null,
  asset_class: "crypto", instrument_type: "spot", base_currency: "BTC", quote_currency: "USDT",
  is_active: true, updated_at: "" };

function routes() {
  return mockFetch((url) => {
    if (url.startsWith("/api/health")) return [200, { status: "ok", version: "x", time: "", components: {} }];
    if (url.startsWith("/api/backtest/strategies"))
      return [200, [{ name: "sma_cross", description: "Long while SMA(fast) > SMA(slow).",
                      defaults: { fast: 20, slow: 50, mode: "long_only" }, grid: [] },
                    { name: "donchian", description: "Breakout.", defaults: { entry: 20, exit: 10 }, grid: [] }]];
    if (url.includes("/backtest/defaults"))
      return [200, { costs: result.costs, constraints: result.constraints,
                     notes: ["Spot: taker fee ~0.10%.", "Short selling not allowed for this instrument (long/flat only)."] }];
    if (url.endsWith("/capabilities"))
      return [200, { timeframes: ["1h", "4h", "1d"], calendar: null, adjustable: false, adjustment: null,
                     disclosures: false, price_unit: "USDT", exchange: null, notes: [] }];
    if (url === "/api/backtests") return [200, result];
    if (url.startsWith("/api/backtests?")) return [200, [{ ...result, total_return: 0.5, sharpe: 0.4 }]];
    if (url.startsWith("/api/backtests/5")) return [200, result];
    if (url.startsWith("/api/instruments/7")) return [200, inst];
    return [404, { detail: "Not found" }];
  });
}

describe("Backtest page", () => {
  it("prefills assumptions, blocks shorting where not permitted, and runs", async () => {
    const fetchMock = routes();
    renderWithProviders(<App />, "/instruments/7/backtest");
    expect(await screen.findByLabelText("fee_bps")).toHaveValue(10);
    expect(screen.getByText(/not permitted for this instrument/)).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "long_short" })).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("fast"));
    await userEvent.type(screen.getByLabelText("fast"), "10");
    await userEvent.click(screen.getByRole("button", { name: "Run backtest" }));

    expect(await screen.findByText(/no evidence of an edge/)).toBeInTheDocument();
    expect(screen.getByTestId("equity-chart")).toHaveTextContent("2 points");
    expect(screen.getByText("0.40 [-0.20, 1.00]")).toBeInTheDocument(); // Sharpe with CI
    expect(screen.getByText(/OOS -0.30/)).toBeInTheDocument();
    expect(screen.getByText(/changed between folds/)).toBeInTheDocument();

    const post = fetchMock.mock.calls.find(([u, init]) => String(u) === "/api/backtests" && init?.method === "POST");
    const body = JSON.parse(String(post?.[1]?.body));
    expect(body).toMatchObject({ instrument_id: 7, strategy: "sma_cross", allow_short: false,
      params: { fast: 10, slow: 50, mode: "long_only" }, costs: { fee_bps: 10 } });
  });

  it("opens a previous run", async () => {
    routes();
    renderWithProviders(<App />, "/instruments/7/backtest");
    await userEvent.click(await screen.findByRole("button", { name: "#5" }));
    await waitFor(() => expect(screen.getByText(/Run #5, code abc1234/)).toBeInTheDocument());
  });
});
