import { lazy, Suspense } from "react";
import { NavLink, Outlet, Route, Routes } from "react-router";
import { HealthIndicator } from "@/components/HealthIndicator";
import { cn } from "@/lib/utils";
import { DashboardPage } from "@/pages/DashboardPage";
import { InstrumentsPage } from "@/pages/InstrumentsPage";
import { MonitorPage } from "@/pages/MonitorPage";
import { PaperPage } from "@/pages/PaperPage";
import { ProvidersPage } from "@/pages/ProvidersPage";
import { ExperimentsPage } from "@/pages/ExperimentsPage";
import { PortfolioPage } from "@/pages/PortfolioPage";
import { RiskPage } from "@/pages/RiskPage";
import { SourcesPage } from "@/pages/SourcesPage";

// Code-split: the charting library is only downloaded when a chart page is opened.
const BacktestPage = lazy(() =>
  import("@/pages/BacktestPage").then((m) => ({ default: m.BacktestPage })),
);
const InstrumentDetailPage = lazy(() =>
  import("@/pages/InstrumentDetailPage").then((m) => ({ default: m.InstrumentDetailPage })),
);

const NAV = [
  { to: "/", label: "Dashboard" },
  { to: "/instruments", label: "Instruments" },
  { to: "/sources", label: "Data sources" },
  { to: "/ai", label: "AI providers" },
  { to: "/portfolio", label: "Portfolio" },
  { to: "/experiments", label: "Experiments" },
  { to: "/risk", label: "Risk" },
  { to: "/paper", label: "Paper" },
  { to: "/monitor", label: "Monitor" },
];

function Layout() {
  return (
    <div className="min-h-screen">
      <header className="flex items-center justify-between gap-4 border-b px-4 py-3">
        <div className="flex items-center gap-6">
          <span className="font-semibold tracking-tight">Forsyn</span>
          <nav className="flex gap-1 text-sm">
            {NAV.map((n) => (
              <NavLink
                key={n.to}
                to={n.to}
                end={n.to === "/"}
                className={({ isActive }) =>
                  cn(
                    "rounded-md px-3 py-1.5 text-muted-foreground hover:bg-muted",
                    isActive && "bg-muted text-foreground",
                  )
                }
              >
                {n.label}
              </NavLink>
            ))}
          </nav>
        </div>
        <HealthIndicator />
      </header>
      <main className="mx-auto max-w-6xl p-4">
        <Suspense fallback={<p className="text-sm text-muted-foreground">Loading…</p>}>
          <Outlet />
        </Suspense>
      </main>
    </div>
  );
}

export function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<DashboardPage />} />
        <Route path="instruments" element={<InstrumentsPage />} />
        <Route path="instruments/:id" element={<InstrumentDetailPage />} />
        <Route path="instruments/:id/backtest" element={<BacktestPage />} />
        <Route path="sources" element={<SourcesPage />} />
        <Route path="ai" element={<ProvidersPage />} />
        <Route path="portfolio" element={<PortfolioPage />} />
        <Route path="experiments" element={<ExperimentsPage />} />
        <Route path="risk" element={<RiskPage />} />
        <Route path="paper" element={<PaperPage />} />
        <Route path="monitor" element={<MonitorPage />} />
        <Route path="*" element={<p className="text-sm">Page not found.</p>} />
      </Route>
    </Routes>
  );
}
