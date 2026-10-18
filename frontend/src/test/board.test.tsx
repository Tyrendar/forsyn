import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { BoardPanel } from "@/components/BoardPanel";
import type { AgentRun, BoardRun } from "@/lib/api";
import { mockFetch, renderWithProviders } from "./utils";

// SYNTHETIC fixtures.
const analysis: AgentRun = {
  id: 9, kind: "analysis", status: "completed", error: null, created_at: null, tasks: [],
  reports: [{
    id: 1, agent: "technical", status: "ok", provider: "zai", model: "glm-4.5-flash", cached_from: null, error: null,
    report: null,
    evidence: { items: [{ id: "T1", statement: "[1d] last close 100 USDT", source: "calc", as_of: null }],
                missing: [], notes: [] },
  }],
};

const cite = { text: "Uptrend on the daily chart.", evidence: ["T1", "technical"] };
const board = (status: string, decided: boolean): BoardRun => ({
  id: 12, kind: "board", status, error: null, created_at: null, analysis_run_id: 9,
  tasks: [{ name: "bull", status: "completed", attempts: 1, provider: "zai", model: "glm", error: null, output: null }],
  facts: { biases: { technical: "bullish", quantitative: "neutral" }, max_confidence: 0.8, shortable: false,
           checks: ["Analysts disagree on bias."] },
  stages: {
    bull: { thesis: "Trend supports a long.", arguments: [cite], counterpoints: [], would_be_wrong_if: [], confidence: 0.6 },
    bear: { thesis: "Edge is not robust.", arguments: [cite], counterpoints: [], would_be_wrong_if: [], confidence: 0.5 },
  },
  decision: decided ? {
    id: 1, decision: "WAIT", confidence: 0.45, provider: "zai", model: "glm-4.5-flash", created_at: null,
    synthesis: {
      decision: "WAIT", confidence: 0.45, horizon: "weeks", summary: "Mixed evidence; wait for confirmation.",
      reasoning: [cite], bull_case: "Trend.", bear_case: "Weak edge.",
      unresolved_disagreements: [{ topic: "Direction", positions: ["technical: bullish", "quant: neutral"],
                                   evidence: ["T1"], would_resolve: "More out-of-sample trades." }],
      key_uncertainties: [], invalidation_conditions: [], what_would_change_decision: [],
    },
  } : null,
});

describe("Investment board panel", () => {
  it("shows the decision first and keeps unresolved disagreements", async () => {
    mockFetch(() => [200, board("completed", true)]);
    renderWithProviders(<BoardPanel analysis={analysis} instrumentId={7} />);
    expect(await screen.findByText("WAIT")).toBeInTheDocument();
    expect(screen.getByText(/confidence 45% · weeks/)).toBeInTheDocument();
    expect(screen.getByText("Unresolved disagreements")).toBeInTheDocument();
    expect(screen.getByText(/technical: bullish vs quant: neutral/)).toBeInTheDocument();
    expect(screen.getAllByText("T1")[0]).toHaveAttribute("title", "[1d] last close 100 USDT");
    expect(screen.getByText("Analysts disagree on bias.")).toBeInTheDocument();
    expect(screen.getByText(/not investment advice/)).toBeInTheDocument();
  });

  it("offers to convene when no board exists, and never invents a decision when incomplete", async () => {
    const calls = mockFetch((url) => [200, url.endsWith("/board") ? null : board("pending", false)]);
    renderWithProviders(<BoardPanel analysis={analysis} instrumentId={7} />);
    fireEvent.click(await screen.findByRole("button", { name: "Convene board" }));
    await screen.findByText("Convene board");
    expect(calls.mock.calls.some(([, init]) => init?.method === "POST")).toBe(true);

    mockFetch(() => [200, board("incomplete", false)]);
    renderWithProviders(<BoardPanel analysis={analysis} instrumentId={7} />);
    expect(await screen.findByText(/Board incomplete: no AI provider/)).toBeInTheDocument();
    expect(screen.queryByText("WAIT")).toBeNull();
    expect(screen.getByRole("button", { name: "Resume board" })).toBeInTheDocument();
  });
});
