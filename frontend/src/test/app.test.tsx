import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import { HealthIndicator } from "@/components/HealthIndicator";
import type { Health, Instrument, Page } from "@/lib/api";
import { mockFetch, renderWithProviders } from "./utils";

const healthy: Health = {
  status: "ok",
  version: "0.1.0",
  time: "2026-01-01T00:00:00Z",
  components: { database: { ok: true, detail: null } },
};

// Synthetic test fixture, not real market metadata.
const steel: Instrument = {
  id: 1,
  venue: { id: 1, code: "TSE", name: "Tehran Stock Exchange", country: "IR", timezone: "Asia/Tehran" },
  external_id: "TEST-0001",
  symbol: "FOOLAD",
  name: "Test Steel Co",
  name_fa: "فولاد آزمایشی",
  asset_class: "equity",
  instrument_type: "stock",
  base_currency: null,
  quote_currency: "IRR",
  is_active: true,
  updated_at: "2026-01-01T00:00:00Z",
};

const page = (items: Instrument[]): Page<Instrument> => ({ items, total: items.length, limit: 50, offset: 0 });

describe("HealthIndicator", () => {
  it("shows ok when all components are healthy", async () => {
    mockFetch(() => [200, healthy]);
    renderWithProviders(<HealthIndicator />);
    expect(await screen.findByText("API ok · v0.1.0")).toBeInTheDocument();
  });

  it("shows degraded components from a 503 body", async () => {
    mockFetch(() => [
      503,
      { ...healthy, status: "degraded", components: { database: { ok: false, detail: "OperationalError" } } },
    ]);
    renderWithProviders(<HealthIndicator />);
    expect(await screen.findByText("Degraded: database down")).toBeInTheDocument();
  });

  it("shows unreachable when the request fails", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    renderWithProviders(<HealthIndicator />);
    expect(await screen.findByText("API unreachable")).toBeInTheDocument();
  });
});

describe("Instruments page", () => {
  it("lists instruments with the Persian name rendered right-to-left", async () => {
    mockFetch((url) => (url.startsWith("/api/health") ? [200, healthy] : [200, page([steel])]));
    renderWithProviders(<App />, "/instruments");
    const fa = await screen.findByText("فولاد آزمایشی");
    expect(fa).toHaveAttribute("dir", "rtl");
    expect(screen.getByText("FOOLAD")).toBeInTheDocument();
  });

  it("sends the Persian search term to the API", async () => {
    const fetchMock = mockFetch((url) => (url.startsWith("/api/health") ? [200, healthy] : [200, page([])]));
    renderWithProviders(<App />, "/instruments");
    await userEvent.type(screen.getByLabelText("Search instruments"), "فولاد");
    await waitFor(() =>
      expect(fetchMock.mock.calls.map((c) => decodeURIComponent(String(c[0])))).toContain(
        "/api/instruments?q=فولاد",
      ),
    );
    expect(await screen.findByText("No instruments match this search.")).toBeInTheDocument();
  });

  it("shows an honest empty state when no instruments exist", async () => {
    mockFetch((url) => (url.startsWith("/api/health") ? [200, healthy] : [200, page([])]));
    renderWithProviders(<App />, "/instruments");
    expect(await screen.findByText(/No instruments yet/)).toBeInTheDocument();
  });

  it("shows an error when the API fails", async () => {
    mockFetch((url) =>
      url.startsWith("/api/health") ? [200, healthy] : [503, { detail: "Database unavailable" }],
    );
    renderWithProviders(<App />, "/instruments");
    expect(
      await screen.findByText("Could not load instruments: Database unavailable (HTTP 503)"),
    ).toBeInTheDocument();
  });
});
