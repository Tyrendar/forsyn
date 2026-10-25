import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { OptionsPanel } from "@/components/OptionsPanel";
import type { VolReport } from "@/lib/api";
import { mockFetch, renderWithProviders } from "./utils";

// SYNTHETIC report shaped like /options/volatility.
const report: VolReport = {
  symbol: "TEST",
  as_of: "2026-10-25T07:00:00+00:00",
  rate_curve: { curve: "IRR-TBILL", kind: "market" },
  expiries: [
    {
      expiry: "2026-11-25", days: 31, T_years: 0.085,
      smile: {
        n: 5, atm_iv: 0.532, atm_basis: "interpolated at k = 0", skew_slope: 0.53, rr25: -0.005, bf25: 0.084,
        points: [-0.2, -0.1, 0, 0.1, 0.2].map((k) => ({ strike: 100 * Math.exp(k), right: "call", k, iv: 0.5 + k * k, delta: 0.5, otm: true })),
      },
      svi: { status: "fitted", rmse_iv: 0.022, fitted_iv: [{ k: -0.2, iv: 0.54 }, { k: 0.2, iv: 0.54 }] },
      realized: { available: true, window_days: 20, close_to_close: 0.36 },
      atm_iv_minus_realized: 0.172,
    },
    {
      expiry: "2026-12-30", days: 66, T_years: 0.18,
      smile: { n: 2, points: [], atm_iv: 0.7 },
      svi: { status: "not_fitted", reason: "needs >= 5 strikes on both sides of the forward" },
      realized: { available: false, reason: "no daily bars" },
    },
  ],
  term_structure: { n: 2, shape: "upward", total_variance_increasing: true },
  calendar_svi: { checked: false, reason: "fewer than two fitted expiries" },
  iv_stats: { available: true, n: 58, current: 0.479, rank: 0.08, percentile: 0.02, min: 0.418, max: 1.142 },
  iv_history: { series: [] },
  notes: ["Implied volatilities are BSM readings of quotes, not forecasts."],
};

describe("Options panel", () => {
  it("shows per-expiry volatility, SVI status, charts and IV rank vs percentile", async () => {
    mockFetch((url) => (url.includes("/options/volatility") ? [200, report] : [404, { detail: "no" }]));
    renderWithProviders(<OptionsPanel id={7} />);
    expect(await screen.findByText("Options and volatility")).toBeInTheDocument();
    expect(await screen.findByText("2026-11-25 (31d)")).toBeInTheDocument();
    expect(screen.getByText("36.0% (20d)")).toBeInTheDocument();
    expect(screen.getByText("fitted (2.2%)")).toBeInTheDocument();
    expect(screen.getByText("not fitted")).toBeInTheDocument();
    expect(screen.getByTestId("smile-chart")).toBeInTheDocument();
    expect(screen.getByTestId("term-chart")).toBeInTheDocument();
    expect(screen.getByText(/rank 0.08 · percentile 0.02/)).toBeInTheDocument();
    expect(screen.getByText(/not forecasts/)).toBeInTheDocument();
  });

  it("says when there are no contracts", async () => {
    mockFetch(() => [200, { ...report, expiries: [] }]);
    renderWithProviders(<OptionsPanel id={7} />);
    expect(await screen.findByText(/No live option contracts stored/)).toBeInTheDocument();
  });
});
