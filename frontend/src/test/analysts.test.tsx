import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AnalystsPanel } from "@/components/AnalystsPanel";
import type { AgentRun } from "@/lib/api";
import { mockFetch, renderWithProviders } from "./utils";

// SYNTHETIC fixtures.
const evidence = {
  items: [
    { id: "T1", statement: "[1d] last close 100 USDT; data freshness fresh", source: "calc:technical 1d", as_of: null },
    { id: "T2", statement: "[1d] support level 95 (-5.0% from close, 3 touches)", source: "calc:technical 1d", as_of: null },
  ],
  missing: [],
  notes: [],
};

const run = (status: string, reports: AgentRun["reports"]): AgentRun => ({
  id: 9, kind: "analysis", status, error: null, created_at: null, reports,
  tasks: [{ name: "evidence", status: "completed", attempts: 1, provider: null, model: null, error: null, output: null }],
});

const technical: AgentRun["reports"][number] = {
  id: 1, agent: "technical", status: "ok", provider: "zai", model: "glm-4.5-flash", cached_from: null, error: null,
  evidence,
  report: {
    bias: "bullish", confidence: 0.62, horizon: "weeks", summary: "Uptrend with support nearby.",
    key_points: [{ text: "Price holds above support.", evidence: ["T2"] }],
    risks: [{ text: "Overbought momentum.", evidence: ["T1"] }],
    invalidation_conditions: ["Daily close below 95."], missing_information: ["Order book depth."], assumptions: [],
    trend_by_timeframe: { "1d": "uptrend" },
    entry_candidates: [{ price: 101, description: "Break above recent high", evidence: ["T1"] }],
    stop_candidates: [{ price: 94, description: "Below support", evidence: ["T2"] }], targets: [],
  },
};

function routes(r: AgentRun) {
  mockFetch((url) => {
    if (url.includes("/agent-runs?")) return [200, [r]];
    if (url.endsWith("/board")) return [200, null];
    if (url.startsWith("/api/agent-runs/9")) return [200, r];
    return [404, { detail: "Not found" }];
  });
}

describe("AI analysts panel", () => {
  it("shows conclusions first with evidence chips that reveal the cited facts", async () => {
    routes(run("completed", [technical]));
    renderWithProviders(<AnalystsPanel id={7} />);
    expect(await screen.findByText(/bullish · confidence 62% · weeks/)).toBeInTheDocument();
    expect(screen.getByText("Uptrend with support nearby.")).toBeInTheDocument();
    const chip = screen.getAllByText("T2")[0];
    expect(chip).toHaveAttribute("title", "[1d] support level 95 (-5.0% from close, 3 touches)");
    expect(screen.getByText("Stop-loss candidates")).toBeInTheDocument();
    expect(screen.getByText(/via zai\/glm-4.5-flash/)).toBeInTheDocument();
    expect(screen.getByText(/Not investment advice/)).toBeInTheDocument();
  });

  it("shows an incomplete analysis honestly, without a fabricated report", async () => {
    routes(run("incomplete", [{ ...technical, status: "failed", report: null,
      error: "LlmUnavailable: no eligible provider succeeded" }]));
    renderWithProviders(<AnalystsPanel id={7} />);
    expect(await screen.findByText(/Analysis incomplete: no AI provider/)).toBeInTheDocument();
    expect(screen.getByText("analysis incomplete")).toBeInTheDocument();
    expect(screen.queryByText(/confidence/)).toBeNull();
    expect(screen.getByRole("button", { name: "Update analysis" })).toBeInTheDocument();
  });
});
