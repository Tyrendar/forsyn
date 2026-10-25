import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { Plain } from "@/components/Evidence";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

const fmt = (x: number | null | undefined, d = 6) =>
  x == null ? "n/a" : Number(x.toPrecision(d)).toLocaleString();

/** Deterministic trade plan + independent risk gate verdict. Nothing is executed. */
export function TradePlanPanel({ instrumentId }: { instrumentId: number }) {
  const qc = useQueryClient();
  const key = ["tradePlans", instrumentId];
  const latest = useQuery({ queryKey: key, queryFn: () => api.tradePlans(instrumentId) });
  const build = useMutation({
    mutationFn: () => api.buildPlan(instrumentId),
    onSuccess: () => qc.invalidateQueries({ queryKey: key }),
  });
  const paper = useMutation({
    mutationFn: (planId: number) => api.openPaper(planId),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["paperPositions"] }),
  });
  const row = latest.data?.[0];
  const p = row?.plan;

  return (
    <div className="space-y-3 border-t pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <CardTitle className="mb-0">Trade plan &amp; risk gate</CardTitle>
        <Button onClick={() => build.mutate()} disabled={build.isPending}>
          {row ? "Rebuild plan" : "Build trade plan"}
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        Calculated by the app, not by AI: levels from support/resistance and ATR, costs from venue assumptions,
        size from your <Link to="/risk" className="underline">risk settings</Link>. An independent risk gate
        re-checks everything and can veto any plan. Nothing is executed.
      </p>
      {build.error && <p className="text-sm text-bad">{build.error.message}</p>}
      {row && p && (
        <Card className="space-y-3">
          <div className="flex flex-wrap items-center gap-3">
            <span
              className={cn(
                "rounded border-2 px-2 py-0.5 text-sm font-semibold",
                row.approved ? "border-ok text-ok" : "border-bad text-bad",
              )}
            >
              {row.approved ? "RISK GATE: APPROVED" : `RISK GATE: VETOED (${row.risk.vetoes})`}
            </span>
            <span className="text-sm text-muted-foreground">
              {p.status === "plan" ? p.setup : p.reason}
            </span>
            {row.approved && p.status === "plan" && !paper.isSuccess && (
              <Button variant="outline" onClick={() => paper.mutate(row.id)} disabled={paper.isPending}>
                Open paper position
              </Button>
            )}
          </div>
          {paper.isSuccess && (
            <p className="text-sm text-ok">
              Paper order placed (simulated, nothing sent to a broker). Track it on the{" "}
              <Link to="/paper" className="underline">Paper</Link> page.
            </p>
          )}
          {paper.error && <p className="text-sm text-bad">{paper.error.message}</p>}
          {p.status === "plan" && p.entry && p.stop && p.economics && (
            <div className="grid gap-3 text-sm md:grid-cols-2">
              <div className="num space-y-1">
                <div>
                  <span className="text-muted-foreground">Entry zone:</span> {fmt(p.entry.zone[0])} –{" "}
                  {fmt(p.entry.zone[1])} <span className="text-xs text-muted-foreground">({p.entry.method})</span>
                </div>
                <div>
                  <span className="text-muted-foreground">Stop:</span> {fmt(p.stop.price)}{" "}
                  <span className="text-xs text-muted-foreground">({p.stop.method})</span>
                </div>
                {p.targets?.map((t, i) => (
                  <div key={t.price}>
                    <span className="text-muted-foreground">Target {i + 1}:</span> {fmt(t.price)}{" "}
                    <span className="text-xs text-muted-foreground">({t.method})</span>
                  </div>
                ))}
              </div>
              <div className="num space-y-1">
                <div>
                  <span className="text-muted-foreground">Reward-to-risk (target 1):</span>{" "}
                  {fmt(p.economics.rr_before_costs, 3)} before costs · {fmt(p.economics.rr_after_costs, 3)} after
                </div>
                <div>
                  <span className="text-muted-foreground">Round-trip costs:</span>{" "}
                  {p.economics.round_trip_cost_pct.toFixed(2)}%
                </div>
                {p.size ? (
                  <>
                    <div>
                      <span className="text-muted-foreground">Size:</span> {fmt(p.size.quantity, 8)} units ·{" "}
                      {fmt(p.size.notional)} {p.size.currency} · {p.size.leverage.toFixed(2)}x
                    </div>
                    <div>
                      <span className="text-muted-foreground">Loss at stop:</span> {fmt(p.size.loss_at_stop)}{" "}
                      {p.size.currency} ({p.size.loss_at_stop_pct_of_capital.toFixed(2)}% of capital; bound by{" "}
                      {p.size.binding_cap})
                    </div>
                  </>
                ) : (
                  <div className="text-warn">Not sized: set capital and risk per trade.</div>
                )}
              </div>
            </div>
          )}
          <div>
            <div className="text-xs font-medium text-muted-foreground">Risk checks</div>
            <ul className="space-y-0.5 text-sm">
              {row.risk.checks.map((c) => (
                <li key={c.check}>
                  <span className={c.passed ? "text-ok" : c.severity === "veto" ? "text-bad" : "text-warn"}>
                    {c.passed ? "✓" : c.severity === "veto" ? "✗" : "!"} {c.check}
                  </span>{" "}
                  <span className="text-muted-foreground">{c.detail}</span>
                </li>
              ))}
            </ul>
          </div>
          {p.exits && (
            <>
              <Plain title="Cancel if" items={p.exits.cancel_if} />
              <Plain title="Invalidation (from the board)" items={p.exits.invalidation} />
              <p className="text-xs text-muted-foreground">{p.exits.holding_period}</p>
            </>
          )}
          {p.setup_evidence && (
            <div>
              <div className="text-xs font-medium text-muted-foreground">
                Technical setups for this direction (read-only)
              </div>
              {p.setup_evidence.availability === "available" ? (
                <p className="text-sm">
                  {p.setup_evidence.live_setups.length
                    ? p.setup_evidence.live_setups
                        .map((x) => `${x.name} (${x.status}, signal ${x.signal.slice(0, 10)}, validation ${x.validation})`)
                        .join("; ")
                    : "No live setup in this direction."}{" "}
                  <span className="text-muted-foreground">
                    Family labels:{" "}
                    {Object.entries(p.setup_evidence.family_labels)
                      .map(([k, v]) => `${k.replace("_", " ")} ${v.replace("_", " ")}`)
                      .join(", ")}
                  </span>
                </p>
              ) : (
                <p className="text-sm text-muted-foreground">Event study {p.setup_evidence.availability}.</p>
              )}
              <p className="text-xs text-muted-foreground">{p.setup_evidence.note}</p>
            </div>
          )}
          {p.events && (
            <div>
              <div className="text-xs font-medium text-muted-foreground">Recent filings</div>
              <ul className="list-disc ps-4 text-sm" dir="auto">
                {p.events.map((e) => (
                  <li key={e.title + e.date}>
                    {e.date} — {e.title}
                  </li>
                ))}
              </ul>
              <p className="text-xs text-muted-foreground">{p.events_note}</p>
            </div>
          )}
          <Plain title="Limitations" items={p.limitations} />
          <p className="text-xs text-muted-foreground">
            Research and paper trading only; not investment advice. Live execution is not implemented.
          </p>
        </Card>
      )}
    </div>
  );
}
