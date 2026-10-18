import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

const LEVEL_TONE: Record<string, string> = { info: "text-muted-foreground", warn: "text-warn", error: "text-bad" };

/** Alerts, workflow health and AI-provider health. */
export function MonitorPage() {
  const qc = useQueryClient();
  const alerts = useQuery({ queryKey: ["alerts"], queryFn: () => api.alerts(), refetchInterval: 30_000 });
  const status = useQuery({ queryKey: ["monitorStatus"], queryFn: api.monitorStatus, refetchInterval: 30_000 });
  const ack = useMutation({
    mutationFn: (id?: number) => api.ackAlerts(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["alerts"] });
      qc.invalidateQueries({ queryKey: ["monitorStatus"] });
    },
  });
  const s = status.data;

  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Monitor</h1>
      <Card className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <CardTitle className="mb-0">Alerts{s ? ` (${s.unacknowledged_alerts} new)` : ""}</CardTitle>
          <Button variant="outline" onClick={() => ack.mutate(undefined)} disabled={ack.isPending}>
            Acknowledge all
          </Button>
        </div>
        {(alerts.data ?? []).length === 0 && <p className="text-sm text-muted-foreground">No alerts.</p>}
        <ul className="space-y-1 text-sm">
          {(alerts.data ?? []).map((a) => (
            <li key={a.id} className={cn("flex items-start justify-between gap-2", a.acknowledged && "opacity-60")}>
              <span>
                <span className={cn("font-medium", LEVEL_TONE[a.level])}>{a.kind}</span>{" "}
                <span dir="auto">{a.message}</span>{" "}
                <span className="text-xs text-muted-foreground">{a.created_at?.slice(0, 16).replace("T", " ")}</span>
              </span>
              {!a.acknowledged && (
                <Button variant="outline" onClick={() => ack.mutate(a.id)} disabled={ack.isPending}>
                  OK
                </Button>
              )}
            </li>
          ))}
        </ul>
      </Card>
      <div className="grid gap-4 md:grid-cols-2">
        <Card className="space-y-2 text-sm">
          <CardTitle className="mb-0">Workflows (7 days)</CardTitle>
          <p>
            {s && Object.keys(s.workflow_runs_7d).length > 0
              ? Object.entries(s.workflow_runs_7d).map(([k, n]) => `${k}: ${n}`).join(" · ")
              : "No runs."}
          </p>
          <ul className="space-y-0.5 text-xs">
            {s?.recent_runs.map((r) => (
              <li key={r.id}>
                #{r.id} {r.kind} <span dir="auto">{r.subject}</span>{" "}
                <span className={r.status === "completed" ? "text-ok" : r.status === "incomplete" ? "text-warn" : ""}>
                  {r.status}
                </span>
                {r.error && <span className="text-muted-foreground"> — {r.error.slice(0, 120)}</span>}
              </li>
            ))}
          </ul>
        </Card>
        <Card className="space-y-2 text-sm">
          <CardTitle className="mb-0">AI providers (24 h)</CardTitle>
          {s && Object.keys(s.llm_calls_24h).length > 0 ? (
            <ul className="text-sm">
              {Object.entries(s.llm_calls_24h).map(([p, c]) => (
                <li key={p}>
                  {p}: {c.ok} ok · <span className={c.error ? "text-bad" : ""}>{c.error} failed</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-muted-foreground">No AI calls in the last 24 hours.</p>
          )}
          <p className="text-xs text-muted-foreground">
            Details and fallback logs on the <Link to="/ai" className="underline">AI providers</Link> page.
          </p>
          <div className="border-t pt-2 text-xs text-muted-foreground">
            Paper monitor:{" "}
            {s?.last_monitor
              ? `last run ${s.last_monitor.at.slice(0, 16).replace("T", " ")} UTC, ${s.last_monitor.positions} active position(s), ${s.last_monitor.events} event(s)`
              : "not run since the API started"}
          </div>
        </Card>
      </div>
    </div>
  );
}
