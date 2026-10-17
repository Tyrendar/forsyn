import { useQuery } from "@tanstack/react-query";
import { Card, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";

export function DashboardPage() {
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, retry: false });

  return (
    <div className="space-y-4">
      <h1 className="text-lg font-semibold">Dashboard</h1>
      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardTitle>System</CardTitle>
          {health.isError ? (
            <p className="text-sm text-bad">The backend API is not reachable.</p>
          ) : health.data ? (
            <ul className="space-y-1 text-sm">
              {Object.entries(health.data.components).map(([name, c]) => (
                <li key={name} className="flex justify-between">
                  <span className="capitalize">{name}</span>
                  <span className={c.ok ? "text-ok" : "text-bad"}>
                    {c.ok ? "ok" : `down (${c.detail ?? "unknown"})`}
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-muted-foreground">Checking…</p>
          )}
        </Card>
        <Card>
          <CardTitle>Market data</CardTitle>
          <p className="text-sm text-muted-foreground">
            Crypto venues are configured on the Data sources page. Watchlists and analysis will
            appear here in later milestones.
          </p>
        </Card>
      </div>
    </div>
  );
}
