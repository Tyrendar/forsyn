import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { TradePlanPanel } from "@/components/TradePlanPanel";
import type { RiskSettings, TradePlanRow } from "@/lib/api";
import { RiskPage } from "@/pages/RiskPage";
import { mockFetch, renderWithProviders } from "./utils";

// SYNTHETIC fixtures.
const empty: RiskSettings = {
  capital: {}, risk_per_trade_pct: null, max_position_pct: null, max_total_exposure_pct: null,
  max_leverage: null, min_reward_risk: null, max_adv_pct: null, allow_short: false,
  entry_valid_bars: null, max_holding_bars: null,
};
const REQUIRED = ["risk_per_trade_pct", "max_position_pct", "max_total_exposure_pct", "max_leverage",
  "min_reward_risk", "max_adv_pct"];

const vetoed: TradePlanRow = {
  id: 3, status: "plan", direction: "long", approved: false, created_at: null,
  plan: {
    status: "plan", board_decision: "BUY / LONG CANDIDATE", decision_as_of: null, direction: "long",
    setup: "long after the board's BUY / LONG CANDIDATE decision (confidence 60%)",
    entry: { reference: 100, zone: [97.5, 100], method: "limit within 0.5 ATR" },
    stop: { price: 90, method: "2 ATR from the close" },
    targets: [{ price: 110, method: "2 ATR from the close (no resistance level ahead)" }],
    economics: { risk: 10, reward: 10, rr_before_costs: 1, rr_after_costs: 0.97, round_trip_cost_pct: 0.28,
                 cost_note: "Spot", loss_at_stop: 10.27 },
    size: null,
    exits: { entry_valid_bars: null, max_holding_bars: null, holding_period: "Not estimated.",
             cancel_if: ["a daily close beyond the stop before entry"], invalidation: [] },
    events: [], events_note: "No forward calendar.", limitations: ["Daily data freshness: fresh."],
  },
  risk: {
    approved: false, vetoes: 1, evaluated_at: "",
    checks: [
      { check: "risk settings configured", passed: false, severity: "veto",
        detail: "Not configured: capital[USDT]. No defaults are assumed." },
      { check: "data freshness", passed: true, severity: "veto", detail: "Daily data is fresh." },
    ],
  },
};

describe("Trade plan panel", () => {
  it("shows the gate verdict first, with every check and the unsized plan", async () => {
    mockFetch(() => [200, [vetoed]]);
    renderWithProviders(<TradePlanPanel instrumentId={7} />);
    expect(await screen.findByText("RISK GATE: VETOED (1)")).toBeInTheDocument();
    expect(screen.getByText(/Not configured: capital\[USDT\]/)).toBeInTheDocument();
    expect(screen.getByText(/1 before costs · 0.97 after/)).toBeInTheDocument();
    expect(screen.getByText(/Not sized: set capital and risk per trade/)).toBeInTheDocument();
    expect(screen.getByText(/Live execution is not implemented/)).toBeInTheDocument();
  });

  it("shows the matching technical setups as read-only context", async () => {
    const row: TradePlanRow = {
      ...vetoed,
      plan: {
        ...vetoed.plan,
        setup_evidence: {
          availability: "available",
          live_setups: [{ name: "breakout long", status: "provisional", signal: "2026-10-20T00:00:00+00:00",
                          validation: "weak", rr_after_costs: 1.2 }],
          family_labels: { breakout: "weak", mean_reversion: "insufficient" },
          note: "Read-only. It does not change the entry, stop, size or the risk gate.",
        },
      },
    };
    mockFetch(() => [200, [row]]);
    renderWithProviders(<TradePlanPanel instrumentId={7} />);
    expect(await screen.findByText(/breakout long \(provisional, signal 2026-10-20, validation weak\)/)).toBeInTheDocument();
    expect(screen.getByText(/Family labels: breakout weak, mean reversion insufficient/)).toBeInTheDocument();
    expect(screen.getByText(/does not change the entry, stop, size or the risk gate/)).toBeInTheDocument();
  });
});

describe("Risk settings page", () => {
  it("starts empty, flags missing limits and saves what the user entered", async () => {
    const calls = mockFetch(() => [200, { settings: empty, required: REQUIRED }]);
    renderWithProviders(<RiskPage />);
    expect(await screen.findByText(/Not configured yet: risk_per_trade_pct/)).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText(/USDT=10000/), { target: { value: "usdt=5000" } });
    fireEvent.change(screen.getByLabelText("Risk per trade (% of capital)"), { target: { value: "0.5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.mock.calls.some(([, i]) => i?.method === "PUT")).toBe(true));
    const put = calls.mock.calls.find(([, i]) => i?.method === "PUT");
    const body = JSON.parse(String(put?.[1]?.body));
    expect(body.capital).toEqual({ USDT: 5000 });
    expect(body.risk_per_trade_pct).toBe(0.5);
    expect(body.max_leverage).toBeNull(); // never filled in for the user
  });
});
