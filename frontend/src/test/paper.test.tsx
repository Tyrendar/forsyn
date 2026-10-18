import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { AlertRow, MonitorStatus, PaperPerformance, PaperPosition } from "@/lib/api";
import { MonitorPage } from "@/pages/MonitorPage";
import { PaperPage } from "@/pages/PaperPage";
import { mockFetch, renderWithProviders } from "./utils";

// SYNTHETIC fixtures.
const closed: PaperPosition = {
  id: 1, plan_id: 3, instrument_id: 7, symbol: "BTC/USDT", name: "BTC/USDT spot", name_fa: null,
  direction: "long", currency: "USDT", status: "closed", quantity: 0.5, entry_zone: [97.5, 100],
  stop: 90, target: 120, fill_price: 100, fill_ts: "2026-01-02", exit_price: 120, exit_ts: "2026-01-05",
  exit_reason: "target", bars_held: 3, bars_waiting: 0, last_close: 121, net_pnl: 9.84, costs: 0.16,
  unrealized: false, r_multiple: 1.9, risk_amount: 5.13, notional: 50, last_bar_ts: "2026-01-05",
  events: [{ ts: "2026-01-02", kind: "filled", message: "Entry filled at 100", price: 100 }],
};
const pending: PaperPosition = { ...closed, id: 2, status: "pending", fill_price: null, exit_price: null,
  exit_reason: null, net_pnl: null, r_multiple: null, events: [] };
const perf: PaperPerformance = {
  currency: "USDT", closed_trades: 1, wins: 1, win_rate: 1, realized_net: 9.84, avg_r: 1.9,
  open_positions: 0, unrealized_net: 0, exposure: 50, note: "Few trades say little about an edge.",
};

describe("Paper trading page", () => {
  it("shows simulated results with costs, R and a cancel action for pending orders", async () => {
    const calls = mockFetch((url) => {
      if (url.includes("/paper/performance")) return [200, [perf]];
      if (url.includes("/paper/positions")) return [200, [pending, closed]];
      return [200, { positions: 1, events: 0, refreshed: [], refresh_errors: [] }];
    });
    renderWithProviders(<PaperPage />);
    expect(await screen.findByText(/1 closed trade\(s\) · win rate 100% · avg 1.90R/)).toBeInTheDocument();
    expect(screen.getByText("1.90R")).toBeInTheDocument();
    expect(screen.getByText(/Nothing is sent to a broker/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() =>
      expect(calls.mock.calls.some(([u, i]) => String(u).includes("/paper/positions/2/close") && i?.method === "POST")).toBe(true),
    );
  });
});

describe("Monitor page", () => {
  it("lists alerts, workflow and provider health, and acknowledges", async () => {
    const alert: AlertRow = { id: 5, level: "warn", kind: "workflow", message: "analysis run #4 is incomplete",
      instrument_id: null, position_id: null, acknowledged: false, created_at: "2026-10-18T08:00:00" };
    const status: MonitorStatus = {
      workflow_runs_7d: { completed: 3, incomplete: 1 }, recent_runs: [],
      llm_calls_24h: { zai: { ok: 12, error: 2 } }, last_monitor: null, unacknowledged_alerts: 1,
    };
    const calls = mockFetch((url) =>
      url.includes("/alerts?") || url.endsWith("/alerts") ? [200, [alert]]
        : url.includes("/monitor/status") ? [200, status] : [200, { acknowledged: 1 }],
    );
    renderWithProviders(<MonitorPage />);
    expect(await screen.findByText("analysis run #4 is incomplete")).toBeInTheDocument();
    expect(await screen.findByText(/completed: 3 · incomplete: 1/)).toBeInTheDocument();
    expect(screen.getByText(/zai: 12 ok/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "OK" }));
    await waitFor(() =>
      expect(calls.mock.calls.some(([u]) => String(u).includes("/alerts/acknowledge?alert_id=5"))).toBe(true),
    );
  });
});
