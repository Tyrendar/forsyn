import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StatisticsPanel } from "@/components/StatisticsPanel";
import type { Experiment, TimeSeriesReport } from "@/lib/api";
import { ExperimentsPage } from "@/pages/ExperimentsPage";
import { mockFetch, renderWithProviders } from "./utils";

// SYNTHETIC API responses.
const ts: TimeSeriesReport = {
  available: true, symbol: "TEST", n: 3706,
  stationarity: {
    log_price: { adf: { stat: -0.5, p: 0.961, lags: 2 }, kpss: { stat: 5, p: 0.01, p_at_table_bound: true }, verdict: "unit root (non-stationary)" },
    log_returns: { adf: { stat: -20, p: 0.0001, lags: 1 }, kpss: { stat: 0.1, p: 0.1, p_at_table_bound: true }, verdict: "stationary" },
  },
  breaks: { cusum_mean: { stat: 1, p: 0.18, stable: true },
            variance_regimes: [{ start: "2009-02-18", end: "2021-02-14", n: 2900, sd: 0.02 }, { start: "2021-02-15", end: "2026-10-24", n: 800, sd: 0.024 }] },
  arima: { available: true, order: [1, 0, 1], oos: 500, r2_oos: 0.034, mse_model: 1, mse_random_walk: 1.03,
           dm_vs_random_walk: { p: 0.003 }, direction: { hits: 285, n: 495, p: 0.0009, informative: true } },
  data_quality: { excluded: [{ date: "2025-08-05" }] },
};
const exp = (id: number, kind: string, extra: Partial<Experiment> = {}): Experiment => ({
  id, kind, params: { instrument_id: 1744 }, summary: { arima_r2_oos: 0.034, price: "unit root" },
  data_start: "2009-02-18T00:00:00+00:00", data_end: "2026-10-24T00:00:00+00:00", n_obs: 3709,
  code_version: "abc1234", rerun_of: null, created_at: "2026-10-26T09:00:00+00:00", ...extra,
});

describe("Statistics panel", () => {
  it("runs the diagnostics as a stored experiment and reads them out", async () => {
    mockFetch(() => [200, { ...exp(9, "timeseries"), result: ts }]);
    renderWithProviders(<StatisticsPanel id={1744} />);
    fireEvent.click(screen.getByRole("button", { name: "Run diagnostics" }));
    expect(await screen.findByTestId("stationarity")).toHaveTextContent("≤0.01");
    expect(screen.getByTestId("arima")).toHaveTextContent("ARIMA(1,0,1)");
    expect(screen.getByTestId("arima")).toHaveTextContent("3.40%");
    expect(screen.getByText(/2 variance regime/)).toBeInTheDocument();
    expect(screen.getByText("Stored as experiment #9.")).toBeInTheDocument();
  });
});

describe("Experiments page", () => {
  it("lists runs and backtests and re-runs one", async () => {
    mockFetch((url) => url.includes("/rerun")
      ? [200, { experiment: exp(10, "timeseries", { rerun_of: 9 }),
                comparison: { reproduced: true, code_changed: false, data_range_same: true, differences: {} } }]
      : [200, [exp(9, "timeseries"), exp(3, "backtest")]]);
    renderWithProviders(<ExperimentsPage />);
    expect(await screen.findByTestId("experiments")).toHaveTextContent("backtest #3");
    expect(screen.getAllByRole("button", { name: "Re-run" })).toHaveLength(1); // backtests are listed only
    fireEvent.click(screen.getByRole("button", { name: "Re-run" }));
    expect(await screen.findByText("reproduced")).toBeInTheDocument();
  });
});
