import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AnalystsPanel } from "@/components/AnalystsPanel";
import type { ModelPreferencesOut } from "@/lib/api";
import { mockFetch, renderWithProviders } from "./utils";

// SYNTHETIC fixtures.
const prefs: ModelPreferencesOut = {
  roles: ["technical", "quantitative", "fundamental", "forecast", "board"],
  preferences: { technical: null, quantitative: null, fundamental: null, forecast: null, board: null },
  options: [
    { provider: "zai", provider_name: "Z.ai", model: "glm-4.7-flash", tier: "fast", quality: 78, paid: false,
      configured: true, provider_status: "ok", confirmed: true, selectable: true, blocked_reason: null },
    { provider: "cloudflare", provider_name: "Cloudflare", model: "@cf/openai/gpt-oss-120b", tier: "strong",
      quality: 80, paid: false, configured: true, provider_status: "ok", confirmed: true, selectable: true,
      blocked_reason: null },
    { provider: "zai", provider_name: "Z.ai", model: "glm-5.3", tier: "strong", quality: 89, paid: true,
      configured: true, provider_status: "ok", confirmed: true, selectable: false,
      blocked_reason: "paid models are disabled" },
  ],
};

describe("Model choice per role", () => {
  it("lets each analyst use a different model, sends it with the run and saves it as default", async () => {
    const calls = mockFetch((url) => {
      if (url.includes("/llm/preferences")) return [200, prefs];
      if (url.includes("/agent-runs?")) return [200, []];
      if (url.includes("/agents/run"))
        return [200, { id: 5, kind: "analysis", status: "pending", error: null, created_at: null, tasks: [] }];
      return [200, { id: 5, kind: "analysis", status: "pending", error: null, created_at: null, tasks: [], reports: [] }];
    });
    renderWithProviders(<AnalystsPanel id={7} />);
    fireEvent.click(await screen.findByRole("button", { name: "Models" }));
    const quant = await screen.findByLabelText("Model for Quantitative analyst");
    // Paid models the policy does not allow cannot be picked.
    expect(screen.getAllByRole("option", { name: /glm-5.3.*paid/ })[0]).toBeDisabled();
    fireEvent.change(quant, { target: { value: "cloudflare\u0000@cf/openai/gpt-oss-120b" } });
    fireEvent.change(screen.getByLabelText("Model for Technical analyst"), {
      target: { value: "zai\u0000glm-4.7-flash" },
    });
    expect(screen.getByText(/Technical → glm-4.7-flash · Quantitative → @cf\/openai\/gpt-oss-120b/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Run AI analysts" }));
    await waitFor(() => expect(calls.mock.calls.some(([u]) => String(u).includes("/agents/run"))).toBe(true));
    const run = calls.mock.calls.find(([u]) => String(u).includes("/agents/run"));
    const body = JSON.parse(String(run?.[1]?.body));
    expect(body.models.quantitative).toEqual({ provider: "cloudflare", model: "@cf/openai/gpt-oss-120b" });
    expect(body.models.technical).toEqual({ provider: "zai", model: "glm-4.7-flash" });
    expect(body.models.fundamental).toBeNull(); // Auto
    expect(calls.mock.calls.some(([u, i]) => String(u).includes("/llm/preferences") && i?.method === "PUT")).toBe(true);
  });
});
