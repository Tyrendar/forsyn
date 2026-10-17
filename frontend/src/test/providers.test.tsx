import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { App } from "@/App";
import type { LlmProvider, WorkflowRunOut } from "@/lib/api";
import { mockFetch, renderWithProviders } from "./utils";

const provider = (over: Partial<LlmProvider>): LlmProvider => ({
  code: "mistral", name: "Mistral AI", configured: true, key_env: "MISTRAL_API_KEY", extra_env: [],
  status: "ok", checked_at: "2026-10-17T12:00:00Z", detail: "3 of 3 candidate models confirmed",
  models: [{ id: "mistral-large-latest", tier: "strong", quality: 86, context: 256000, rpm: null,
             rpd: null, verified: true, circuit_open: false, usage_24h: { calls: 4, errors: 1 } }],
  data_use: "Free-mode prompts may be used for training.", free_note: "Free mode.",
  keys_url: "https://console.mistral.ai/api-keys", ...over,
});

const providers = [
  provider({}),
  provider({ code: "groq", name: "Groq", status: "forbidden", detail: "groq: HTTP 403", models: [] }),
  provider({ code: "cloudflare", name: "Cloudflare Workers AI", configured: false, status: "not_configured",
             key_env: "CLOUDFLARE_API_TOKEN", extra_env: ["CLOUDFLARE_ACCOUNT_ID"], models: [] }),
];

const run = (status: string, tasks: WorkflowRunOut["tasks"]): WorkflowRunOut => ({
  id: 3, kind: "llm_selftest", status, error: null, created_at: null, tasks,
});

describe("AI providers page", () => {
  it("shows status, required env vars by name only, and usable providers", async () => {
    const fetchMock = mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, { status: "ok", version: "x", time: "", components: {} }];
      if (url.startsWith("/api/llm/providers")) return [200, providers];
      if (url.startsWith("/api/llm/calls"))
        return [200, [{ at: "2026-10-17T12:00:00Z", provider: "groq", model: "openai/gpt-oss-120b", task: "selftest.strong",
                        status: "error", error_kind: "forbidden", http_status: 403, latency_ms: null, tokens: 0 }]];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/ai");
    expect(await screen.findByText(/Usable now: Mistral AI/)).toBeInTheDocument();
    expect(screen.getByText(/blocked \(403, often geo-blocking: try with VPN\)/)).toBeInTheDocument();
    expect(screen.getByText("CLOUDFLARE_ACCOUNT_ID")).toBeInTheDocument();
    expect(screen.getByText(/forbidden \(403\)/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Re-check providers" }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([u, i]) => String(u) === "/api/llm/providers/check" && i?.method === "POST")).toBe(true),
    );
  });

  it("runs the self-test, shows an incomplete run and offers resume", async () => {
    let resumed = false;
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, { status: "ok", version: "x", time: "", components: {} }];
      if (url.startsWith("/api/llm/providers")) return [200, [provider({ status: "forbidden", models: [] })]];
      if (url.startsWith("/api/llm/calls")) return [200, []];
      if (url.endsWith("/resume")) {
        resumed = true;
        return [200, run("running", [])];
      }
      if (url.startsWith("/api/workflows")) return [200, run("incomplete", [
        { name: "probe", status: "completed", attempts: 1, provider: null, model: null, error: null, output: {} },
        { name: "strong_check", status: "failed", attempts: 1, provider: null, model: null,
          error: "no LLM provider available", output: null }])];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/ai");
    expect(await screen.findByText(/No usable provider/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Run self-test" }));
    expect(await screen.findByText("Self-test #3: incomplete")).toBeInTheDocument();
    expect(screen.getByText(/no LLM provider available/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Resume/ }));
    await waitFor(() => expect(resumed).toBe(true));
  });

  it("explains the cost policy, flags paid models and shows ignored custom config", async () => {
    const deepseek = provider({ code: "deepseek", name: "DeepSeek", models: [
      { id: "deepseek-reasoner", tier: "strong", quality: 90, context: 128000, rpm: null, rpd: null,
        verified: true, paid: true, circuit_open: false, usage_24h: { calls: 0, errors: 0 } }] });
    const policy = { free_only: true, prefer_free: true, paid_providers_enabled: [],
      paid_daily_token_cap: 200000, paid_tokens_24h: { deepseek: 0 },
      config_errors: ["custom provider 'mistral' clashes with an existing provider"] };
    mockFetch((url) => {
      if (url.startsWith("/api/health")) return [200, { status: "ok", version: "x", time: "", components: {} }];
      if (url.startsWith("/api/llm/providers")) return [200, [deepseek]];
      if (url.startsWith("/api/llm/policy")) return [200, policy];
      if (url.startsWith("/api/llm/calls")) return [200, []];
      return [404, { detail: "Not found" }];
    });
    renderWithProviders(<App />, "/ai");
    expect(await screen.findByText("Free-only mode is on.")).toBeInTheDocument();
    expect(screen.getByText("FORSYN_LLM_PAID_PROVIDERS")).toBeInTheDocument();
    expect(screen.getByText("paid")).toBeInTheDocument();
    expect(screen.getByText(/Ignored config: custom provider 'mistral' clashes/)).toBeInTheDocument();
  });
});
