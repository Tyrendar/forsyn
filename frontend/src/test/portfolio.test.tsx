import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { ConstructResult, HoldingsResult } from "@/lib/api";
import { PortfolioPage } from "@/pages/PortfolioPage";
import { mockFetch, renderWithProviders } from "./utils";

// SYNTHETIC API responses.
const inst = (id: number, symbol: string) => ({
  id, symbol, name: symbol, instrument_type: "stock", quote_currency: "USD", venue: { code: "yahoo", name: "Yahoo" },
});
const construct: ConstructResult = {
  base_currency: "USD", frequency: "weekly", periods: 1360, first: "2000-09-01", last: "2026-10-16", level: 0.99,
  assets: [{ symbol: "AAPL", fx: [], excluded_breaks: [] }, { symbol: "SPY", fx: [], excluded_breaks: [] }],
  full_sample: {
    equal: { available: true, weights: { AAPL: 0.5, SPY: 0.5 }, risk_contributions: { AAPL: 0.7, SPY: 0.3 }, volatility: 0.2,
             episodes: [{ episode: "COVID-19 crash", window: ["2020-02-19", "2020-03-23"], covered: true, portfolio: -0.157 }] },
    mean_variance: { available: false, reason: "needs your risk aversion" },
  },
  out_of_sample: {
    window: 104, rebalance: 4, start: "2002-08-30",
    methods: { equal: { available: true, annual_return: 0.2, volatility: 0.16, sharpe: 1.22, max_drawdown: 0.377,
                        avg_turnover: 0.038, costs_paid: 0.0045,
                        risk: { var_es: { historical: { available: true, var: 0.0494, es: 0.0718 },
                                          parametric: { available: true, var: 0.0483, es: 0.055 },
                                          filtered_historical: { available: false, reason: "too few" } },
                                backtests: { historical: { available: true, exceptions: 22, expected: 11.52,
                                                           kupiec: { lr: 7, p: 0.006 }, christoffersen_independence: { lr: 1, p: 0.3 } } },
                                worst: [] } } },
  },
  notes: ["Weekly returns because the series trade on different calendars."],
};
const holdings: HoldingsResult = {
  base: "USD", level: 0.99, total_value: 9852, gross_delta_exposure: 9852,
  holdings: [{ id: 1, symbol: "AAPL", qty: 5, price: 347.73, price_basis: "last close", currency: "USD", value: 1738.65,
               delta_exposure: 1738.65, model: null, sigma: null }],
  concentration: [{ factor: "AAPL", net_exposure: 1738.65, share_of_gross: 1 }],
  scenarios: { available: true, frequency: "weekly", periods: 118, var: 985, es: 1206, var_pct_of_value: 0.0999,
               method: "historical full repricing", worst: [{ date: "2026-06-05", pnl: -1391 }] },
  episodes: [{ episode: "COVID-19 crash", covered: false }],
  user_shock: { total: -347.73, positions: [{ symbol: "AAPL", pnl: -347.73 }] },
  fx: [],
};

describe("Portfolio page", () => {
  it("builds from picked instruments and shows weights, out-of-sample risk and holdings risk", async () => {
    const fetch = mockFetch((url) =>
      url.includes("/instruments?") ? [200, { items: url.includes("SPY") ? [inst(2, "SPY")] : [inst(1, "AAPL")], total: 1 }]
        : url.includes("/portfolio/construct") ? [200, construct]
          : url.includes("/portfolio/holdings") ? [200, holdings] : [404, { detail: "no" }]);
    renderWithProviders(<PortfolioPage />);
    const [search] = screen.getAllByLabelText("search instruments");
    fireEvent.change(search, { target: { value: "AAPL" } });
    fireEvent.click(await screen.findByRole("button", { name: /AAPL/ }));
    fireEvent.change(search, { target: { value: "SPY" } });
    fireEvent.click(await screen.findByRole("button", { name: /SPY · yahoo/ }));
    fireEvent.click(screen.getByRole("button", { name: "Compare methods" }));
    expect(await screen.findByTestId("weights")).toHaveTextContent("50.0% (70%)");
    const sent = JSON.parse(String(fetch.mock.calls.find((c) => String(c[0]).includes("construct"))?.[1]?.body));
    expect(sent).toMatchObject({ instrument_ids: [1, 2], base_currency: "USD", risk_aversion: null });
    expect(sent.methods).not.toContain("mean_variance"); // no risk aversion given: not run
    expect(screen.getByTestId("oos")).toHaveTextContent("22 vs 11.52 expected, Kupiec p 0.006");
    expect(screen.getByTestId("episodes")).toHaveTextContent("-15.7%");
    fireEvent.click(screen.getByRole("button", { name: "Measure risk" }));
    expect(await screen.findByTestId("holdings-var")).toHaveTextContent("VaR 985 (10.0%)");
    expect(screen.getByText(/Your shock: P&L -347.73/)).toBeInTheDocument();
  });
});
