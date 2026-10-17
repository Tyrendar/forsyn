import { NavLink, Outlet, Route, Routes } from "react-router";
import { HealthIndicator } from "@/components/HealthIndicator";
import { cn } from "@/lib/utils";
import { DashboardPage } from "@/pages/DashboardPage";
import { InstrumentsPage } from "@/pages/InstrumentsPage";

const NAV = [
  { to: "/", label: "Dashboard" },
  { to: "/instruments", label: "Instruments" },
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
                end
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
        <Outlet />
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
        <Route path="*" element={<p className="text-sm">Page not found.</p>} />
      </Route>
    </Routes>
  );
}
