import { useMutation } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { api, type VolForecast, type VolHorizon } from "@/lib/api";
import { cn } from "@/lib/utils";

const pct = (x: number | null | undefined) => (x == null ? "–" : `${(x * 100).toFixed(1)}%`);
const ORDER = ["ewma", "garch", "gjr", "egarch", "har"];
const cell = (h: VolForecast["term_structure"]["horizons"][number], k: string) =>
  typeof h[k] === "object" ? (h[k] as VolHorizon) : undefined;

function Body({ v }: { v: VolForecast }) {
  const ev = v.evaluation;
  const ts = v.term_structure;
  if (!ev.available) return <p className="text-sm text-muted-foreground">{ev.reason}</p>;
  const models = ORDER.filter((k) => ev.models[k]);
  const tsModels = ts.available ? ORDER.filter((k) => ts.horizons[0] && cell(ts.horizons[0], k)) : [];
  return (
    <div className="space-y-3 text-sm">
      <p>
        Preferred: <b>{ev.models[ev.preferred].label}</b>{" "}
        <span className="text-muted-foreground">({ev.preferred_reason})</span>
      </p>
      <table className="num text-xs" data-testid="model-table">
        <thead className="text-muted-foreground">
          <tr><th className="pe-3 text-start">model</th><th className="pe-3">QLIKE</th><th className="pe-3">vs EWMA (DM p)</th>
            <th className="pe-3">persistence</th><th className="pe-3 text-start">refits</th></tr>
        </thead>
        <tbody>
          {models.map((k) => {
            const m = ev.models[k];
            const dm = m.vs_ewma;
            return (
              <tr key={k} className={cn(k === ev.preferred && "font-semibold")}>
                <td className="pe-3">{m.label}</td>
                <td className="pe-3">{m.qlike == null ? m.status : m.qlike.toFixed(4)}</td>
                <td className={cn("pe-3", dm?.p != null && dm.p < 0.05 && (dm.mean_diff < 0 ? "text-ok" : "text-bad"))}>
                  {dm?.p == null ? "–" : `${dm.mean_diff < 0 ? "better" : "worse"}, p ${dm.p.toFixed(3)}`}
                </td>
                <td className="pe-3">{m.persistence ? `${m.persistence.min.toFixed(3)}–${m.persistence.max.toFixed(3)}` : "–"}</td>
                <td className="text-muted-foreground">
                  {m.status !== "ok" ? m.reason ?? m.status : m.refits ? `${m.refits}${m.failed_refits ? `, ${m.failed_refits} failed` : ""}` : "none (fixed λ)"}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="text-xs text-muted-foreground">
        One-step forecasts over the last {ev.oos} daily returns (from {ev.oos_start.slice(0, 10)}), refit every {ev.refit_every}; target: {ev.target}.
        {ev.data_quality.excluded.length > 0 && ` ${ev.data_quality.excluded.length} returns beyond any daily price band were excluded as data breaks.`}
        {ev.data_quality.locked_share != null && ` ${pct(ev.data_quality.locked_share)} of recent sessions were limit-locked (variance understated).`}
      </p>
      {ts.available && (
        <table className="num text-xs" data-testid="forecast-terms">
          <thead className="text-muted-foreground">
            <tr><th className="pe-3 text-start">sessions</th>{tsModels.map((k) => <th key={k} className="pe-3">{k.toUpperCase()}</th>)}</tr>
          </thead>
          <tbody>
            {ts.horizons.map((h) => (
              <tr key={h.days}>
                <td className="pe-3">{h.days}</td>
                {tsModels.map((k) => (
                  <td key={k} className={cn("pe-3", ts.fits[k]?.implausible && "text-warn")}>{pct(cell(h, k)?.sigma_annual)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {v.options.length > 0 && (
        <table className="num text-xs" data-testid="iv-vs-forecast">
          <thead className="text-muted-foreground">
            <tr><th className="pe-3 text-start">option expiry</th><th className="pe-3">sessions</th><th className="pe-3">ATM IV</th>
              <th className="pe-3">forecast</th><th className="pe-3">IV − forecast</th></tr>
          </thead>
          <tbody>
            {v.options.map((o) => (
              <tr key={o.expiry}>
                <td className="pe-3">{o.expiry}</td><td className="pe-3">{o.days}</td><td className="pe-3">{pct(o.atm_iv)}</td>
                <td className="pe-3">{pct(o.forecast_annual)}</td><td className="pe-3">{pct(o.iv_minus_forecast)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <ul className="list-disc ps-4 text-xs text-muted-foreground">{v.notes.map((n) => <li key={n}>{n}</li>)}</ul>
    </div>
  );
}

/** Volatility models compared out of sample; computed on request (a few seconds). */
export function VolForecastPanel({ id }: { id: number }) {
  const q = useMutation({
    mutationFn: () => api.runExperiment<VolForecast>("volforecast", { instrument_id: id }),
  });
  const on = !q.isIdle;
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <CardTitle>Volatility models</CardTitle>
        {!on && <Button variant="outline" onClick={() => q.mutate()}>Compare models</Button>}
      </div>
      {!on && <p className="text-xs text-muted-foreground">EWMA, GARCH, GJR-GARCH, EGARCH and HAR, tested out of sample on daily returns.</p>}
      {q.isPending && <p className="text-sm text-muted-foreground">Fitting and testing models…</p>}
      {q.error && <p className="text-sm text-bad">{q.error.message}</p>}
      {q.data?.result && <Body v={q.data.result} />}
      {q.data && <p className="text-xs text-muted-foreground">Stored as experiment #{q.data.id}.</p>}
    </Card>
  );
}
