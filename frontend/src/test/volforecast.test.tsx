import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { PerpetualPanel } from "@/components/PerpetualPanel";
import { VolForecastPanel } from "@/components/VolForecastPanel";
import type { PerpetualReport, VolForecast } from "@/lib/api";
import { mockFetch, renderWithProviders } from "./utils";

// SYNTHETIC responses shaped like the API.
const model = (label: string, qlike: number, p: number | null) => ({
  label, status: "ok", qlike, refits: 24, failed_refits: 0,
  persistence: p == null ? null : { min: 0.97, median: 0.98, max: 0.999 },
  vs_ewma: p == null ? null : { mean_diff: -0.01, stat: -1, p },
});
const forecast: VolForecast = {
  symbol: "TEST", periods_per_year: 240,
  evaluation: {
    available: true, oos: 500, oos_start: "2024-03-02T00:00:00+00:00", refit_every: 21,
    target: "squared daily log return (percent^2)", preferred: "ewma",
    preferred_reason: "GARCH(1,1) has the lowest QLIKE but is not significantly better than EWMA (p 0.571)",
    models: { ewma: model("EWMA (lambda 0.94)", 2.7157, null), garch: model("GARCH(1,1)", 2.7075, 0.571) },
    data_quality: { excluded: [{ date: "2025-08-05", log_return_pct: -86.8 }], locked_share: 0.1 },
  },
  term_structure: {
    available: true, fits: { ewma: { status: "ok" }, garch: { status: "ok" } },
    horizons: [{ days: 21, ewma: { sigma_annual: 0.354, sigma_horizon: 0.1 }, garch: { sigma_annual: 0.388, sigma_horizon: 0.11 } }],
  },
  options: [{ expiry: "2026-11-25", days: 20, atm_iv: 0.534, forecast_annual: 0.354, iv_minus_forecast: 0.18 }],
  notes: ["Forecasts are statistical estimates of variance, not trade signals."],
};
const perp: PerpetualReport = {
  symbol: "BTC/USDT:USDT", convention: "rate per funding interval; positive = longs pay shorts",
  funding: {
    available: true, n: 1095, first: "2025-10-26T00:00:00+00:00", interval_hours: 8, gaps: 0,
    last: { ts: "2026-10-25T16:00:00+00:00", rate: 0.0001 },
    windows: [{ days: 30, n: 90, complete: true, sum: 0.0044, annualized: 0.0536, positive_share: 0.91, min: -5.5e-5, max: 1e-4 }],
    series: [{ ts: "a", rate: 1e-4 }, { ts: "b", rate: -5e-5 }],
  },
  latest: { ts: "2026-10-25T20:52:00+00:00", last: 80396.7, mark: 80399, index: 80436.79, premium_mark_vs_index: -0.00047,
            open_interest_contracts: 10125197, open_interest_value: 814e6, volume_24h: 1829 },
  basis: { available: true, spot: "BTC/USDT", last: { date: "2026-10-24", basis: -0.00054 }, mean_90: -0.000424, min_90: -0.0009, max_90: 0.0002 },
  notes: ["Funding is what holders paid in the past; future rates can differ and change sign."],
};

describe("Volatility models panel", () => {
  it("runs on request and shows the comparison, terms and IV vs forecast", async () => {
    const fetch = mockFetch(() => [200, { id: 5, kind: "volforecast", result: forecast }]);
    renderWithProviders(<VolForecastPanel id={7} />);
    expect(fetch).not.toHaveBeenCalled(); // costly: only on request
    fireEvent.click(screen.getByRole("button", { name: "Compare models" }));
    expect(await screen.findByText(/not significantly better than EWMA/)).toBeInTheDocument();
    expect(screen.getByTestId("model-table")).toHaveTextContent("better, p 0.571");
    expect(screen.getByTestId("model-table")).toHaveTextContent("0.970–0.999");
    expect(screen.getByTestId("forecast-terms")).toHaveTextContent("38.8%");
    expect(screen.getByTestId("iv-vs-forecast")).toHaveTextContent("18.0%");
    expect(screen.getByText(/1 returns beyond any daily price band/)).toBeInTheDocument();
    expect(screen.getByText("Stored as experiment #5.")).toBeInTheDocument();
    expect(String(fetch.mock.calls[0][0])).toContain("/experiments");
  });
});

describe("Perpetual panel", () => {
  it("shows funding windows, the chart, mark/index and basis in basis points", async () => {
    mockFetch(() => [200, perp]);
    renderWithProviders(<PerpetualPanel id={969} />);
    expect(await screen.findByTestId("funding-windows")).toHaveTextContent("5.36%");
    expect(screen.getByTestId("funding-chart")).toBeInTheDocument();
    expect(screen.getByText(/index 80,436.79 \(-4.70 bp\)/)).toBeInTheDocument();
    expect(screen.getByText(/Basis vs BTC\/USDT: last -5.40 bp/)).toBeInTheDocument();
    expect(screen.getByText(/positive = longs pay shorts/)).toBeInTheDocument();
  });
});
