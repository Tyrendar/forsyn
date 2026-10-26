import { useMutation } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { api, type TimeSeriesReport } from "@/lib/api";
import { cn } from "@/lib/utils";

const pct = (x: number | null | undefined, d = 1) => (x == null ? "–" : `${(x * 100).toFixed(d)}%`);
const p3 = (p: number | null | undefined) => (p == null ? "–" : p < 0.001 ? "<0.001" : p.toFixed(3));

function Body({ r }: { r: TimeSeriesReport }) {
  if (!r.available) return <p className="text-sm text-muted-foreground">{r.reason}</p>;
  const a = r.arima;
  const regimes = r.breaks.variance_regimes;
  return (
    <div className="space-y-3 text-sm">
      <table className="num text-xs" data-testid="stationarity">
        <thead className="text-muted-foreground">
          <tr><th className="pe-3 text-start">series</th><th className="pe-3">ADF p</th><th className="pe-3">KPSS p</th><th className="pe-3 text-start">reading</th></tr>
        </thead>
        <tbody>
          {(["log_price", "log_returns"] as const).map((k) => {
            const s = r.stationarity[k];
            return (
              <tr key={k}>
                <td className="pe-3">{k === "log_price" ? "log price" : "log returns"}</td>
                <td className="pe-3">{p3(s.adf.p)}</td>
                <td className="pe-3">{s.kpss.p_at_table_bound ? (s.kpss.p <= 0.01 ? "≤0.01" : "≥0.10") : p3(s.kpss.p)}</td>
                <td>{s.verdict}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="text-xs">
        Mean of returns {r.breaks.cusum_mean.stable ? "stable" : "unstable"} by CUSUM (p {p3(r.breaks.cusum_mean.p)}) ·{" "}
        {regimes.length} variance regime(s): {regimes.map((g) => `${g.start.slice(0, 10)} sd ${pct(g.sd, 2)}`).join(" → ")}
      </p>
      {a.available ? (
        <p className="text-xs" data-testid="arima">
          ARIMA({a.order[0]},0,{a.order[2]}) vs random walk, last {a.oos} returns: out-of-sample R²{" "}
          <b className={cn(a.r2_oos > 0 && (a.dm_vs_random_walk.p ?? 1) < 0.05 && "text-ok")}>{pct(a.r2_oos, 2)}</b>, DM p {p3(a.dm_vs_random_walk.p)},{" "}
          {a.direction.informative ? `direction ${a.direction.hits}/${a.direction.n} (p ${p3(a.direction.p)})` : "constant forecast (direction not informative)"}.
          Gross of trading costs.
        </p>
      ) : <p className="text-xs text-muted-foreground">ARIMA: {a.reason}</p>}
      {r.data_quality.excluded.length > 0 && (
        <p className="text-xs text-muted-foreground">{r.data_quality.excluded.length} returns beyond any daily price band excluded as data breaks.</p>
      )}
    </div>
  );
}

/** Stationarity, structural breaks and ARIMA vs random walk; each run is stored as an experiment. */
export function StatisticsPanel({ id }: { id: number }) {
  const run = useMutation({ mutationFn: () => api.runExperiment<TimeSeriesReport>("timeseries", { instrument_id: id }) });
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <CardTitle>Time-series statistics</CardTitle>
        {run.isIdle && <Button variant="outline" onClick={() => run.mutate()}>Run diagnostics</Button>}
      </div>
      {run.isIdle && <p className="text-xs text-muted-foreground">ADF/KPSS stationarity, CUSUM and variance breaks, ARIMA vs a random walk out of sample.</p>}
      {run.isPending && <p className="text-sm text-muted-foreground">Testing…</p>}
      {run.error && <p className="text-sm text-bad">{run.error.message}</p>}
      {run.data?.result && <Body r={run.data.result} />}
      {run.data && <p className="text-xs text-muted-foreground">Stored as experiment #{run.data.id}.</p>}
    </Card>
  );
}
