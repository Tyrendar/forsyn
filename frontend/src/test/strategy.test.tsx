import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StrategyPanel } from "@/components/StrategyPanel";
import type { StrategyResult } from "@/lib/api";
import { mockFetch, renderWithProviders } from "./utils";

// SYNTHETIC chain, templates and analysis shaped like the API responses.
const contract = (id: number, right: "call" | "put", strike: number) => ({
  id, symbol: `${right[0]}${strike}`, right, strike, expiry: "2026-11-18", status: "indicative",
  quotes: { bid: 1, ask: 2, mid: 1.5 }, quote_flags: [], iv: {}, greeks_per_contract: null, spot: 31000,
});
const chain = {
  as_of: "2026-10-25T07:00:00+00:00", parity: [], status_counts: {}, notes: [],
  contracts: [29000, 30000, 31000, 32000].flatMap((k, i) => [contract(2 * i, "call", k), contract(2 * i + 1, "put", k)]),
};
const templates = {
  bull_call_spread: { strikes: 2, expiries: 1, legs: [] },
  straddle: { strikes: 1, expiries: 1, legs: [] },
};
const result: StrategyResult = {
  status: "indicative", reason: null,
  warnings: ["option commissions not modelled (no verified schedule)"],
  assumptions: ["exit, exercise and settlement costs not included"],
  value: {
    basis: "executable", spot: 31000,
    legs: [
      { kind: "option", symbol: "c31000", qty: 1, right: "call", entry: 1200, entry_basis: "ask", sigma: 0.45 },
      { kind: "option", symbol: "c32000", qty: -1, right: "call", entry: 800, entry_basis: "bid", sigma: 0.46 },
    ],
    premium: { net_option_premium: -400000, type: "debit", fees: 0, entry_cost: 400000 },
    expiry: { at_years: 0.07, basis: "exact (piecewise linear payoff at a single expiry)", exact: true,
              breakevens: [31400], max_profit: 600000, max_loss: -400000, unbounded_profit: false, unbounded_loss: false },
    chart: { spot: [29000, 31000, 33000], at_expiry: [-400000, -400000, 600000], today: [-350000, -20000, 450000] },
    greeks: { delta_units: 320, delta_value_per_1pct: 99200, gamma_pnl_per_1pct: -10, vega_per_vol_point: -50, theta_per_day: 900 },
    scenarios: { spot_shocks: [-0.1, 0, 0.1], days: [0], rows: [{ day: 0, vol_shift: 0, pnl: [-300000, -20000, 500000] }] },
    limits: { checked: true, band_pct: 0.03, underlying_band: { min: 30000, max: 32000 }, sessions_needed_per_shock: [4, 0, 4] },
  },
};

describe("Strategy panel", () => {
  it("builds a template around the spot and shows the server's analysis", async () => {
    const fetch = mockFetch((url) =>
      url.includes("/strategies/templates") ? [200, templates]
        : url.includes("/options/valuation") ? [200, chain]
          : url.includes("/strategies") ? [200, result] : [404, { detail: "no" }]);
    renderWithProviders(<StrategyPanel id={7} />);
    expect(await screen.findByText("Option strategies")).toBeInTheDocument();
    expect(await screen.findByLabelText("strike 2")).toHaveValue("32000");
    expect(screen.getByLabelText("strike 1")).toHaveValue("31000"); // nearest to the spot
    fireEvent.click(screen.getByRole("button", { name: "Analyse" }));
    expect(await screen.findByText(/Breakevens at expiry: 31,400/)).toBeInTheDocument();
    const sent = JSON.parse(String(fetch.mock.calls.at(-1)?.[1]?.body));
    expect(sent).toMatchObject({ template: "bull_call_spread", strikes: [31000, 32000], expiries: ["2026-11-18"],
                                 basis: "executable", option_fee_bps: null });
    expect(screen.getByText("600,000")).toBeInTheDocument();
    expect(screen.getByTestId("pnl-chart")).toBeInTheDocument();
    expect(screen.getByTestId("scenario-table")).toHaveTextContent("sessions at the band");
    expect(screen.getByText(/commissions not modelled/)).toBeInTheDocument();
  });
});
