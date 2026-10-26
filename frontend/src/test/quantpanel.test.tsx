import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { QuantPanel } from "@/components/QuantPanel";
import type { QuantStats } from "@/lib/api";
import { renderWithProviders } from "./utils";

// SYNTHETIC response shaped like the API.
const q: QuantStats = {
  bars: 400, annualized_return: 0.1, volatility: 0.3, drawdown: { max_drawdown: 0.28, peak: null, trough: null, recovery: null, longest_days: 10 },
  distribution: { n: 398, skew: 0.1, excess_kurtosis: 1.2 },
  data_breaks: { rule: "Price-limited market: moves beyond ±20% are data breaks.", excluded: [{ date: "2025-08-05T00:00:00+00:00", log_return: -0.868 }] },
  warnings: ["1 data break(s) beyond ±20% excluded (listed)."],
};

describe("QuantPanel", () => {
  it("lists excluded data breaks", () => {
    renderWithProviders(<QuantPanel q={q} />);
    expect(screen.getByText(/Excluded data breaks \(1\): 2025-08-05/)).toBeInTheDocument();
    expect(screen.getByText(/log return -86.8%/)).toBeInTheDocument();
  });

  it("shows nothing extra without breaks", () => {
    renderWithProviders(<QuantPanel q={{ ...q, data_breaks: null, warnings: [] }} />);
    expect(screen.queryByText(/Excluded data breaks/)).toBeNull();
  });
});
