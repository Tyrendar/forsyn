import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router";
import { EquityChart } from "@/components/EquityChart";
import { ErrorBoundary } from "@/components/ErrorBoundary";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { api, type Backtest, type BtMetrics, type CostsIn, type Timeframe } from "@/lib/api";
import { cn } from "@/lib/utils";

const pct = (x: number | null | undefined, d = 1) => (x == null ? "—" : `${(x * 100).toFixed(d)}%`);
const num = (x: number | null | undefined, d = 2) => (x == null ? "—" : x.toFixed(d));

function sharpeText(m: BtMetrics) {
  const s = m.sharpe;
  if (s.value == null) return "n/a";
  return `${num(s.value)} [${num(s.ci95?.[0])}, ${num(s.ci95?.[1])}]`;
}

const ROWS: [string, (m: BtMetrics) => string][] = [
  ["Total return", (m) => pct(m.total_return)],
  ["CAGR", (m) => pct(m.cagr)],
  ["Volatility (ann.)", (m) => pct(m.volatility)],
  ["Sharpe [95% CI]", sharpeText],
  ["Mean return (ann.) 95% CI", (m) => (m.mean_return_annualized_ci95 ? `${pct(m.mean_return_annualized_ci95[0])} … ${pct(m.mean_return_annualized_ci95[1])}` : "—")],
  ["Max drawdown", (m) => pct(m.max_drawdown)],
  ["Longest drawdown", (m) => `${Math.round(m.longest_drawdown_days)} days`],
  ["Closed trades", (m) => `${m.trades_closed}${m.trades_open ? ` (+${m.trades_open} open)` : ""}`],
  ["Win rate", (m) => pct(m.win_rate, 0)],
  ["Payoff (avg win / avg loss)", (m) => num(m.payoff_ratio)],
  ["Expectancy per trade", (m) => pct(m.expectancy_per_trade, 2)],
  ["Profit factor", (m) => num(m.profit_factor)],
  ["Time in market", (m) => pct(m.exposure, 0)],
  ["Costs paid (sum)", (m) => pct(m.costs_paid)],
  ["Blocked executions", (m) => String(m.blocked_executions)],
];

function Result({ r }: { r: Backtest }) {
  const wf = r.walk_forward;
  return (
    <div className="space-y-4">
      {r.warnings.length > 0 && (
        <ul className="space-y-1 text-sm text-warn">
          {r.warnings.map((w) => (
            <li key={w}>⚠ {w}</li>
          ))}
        </ul>
      )}
      <Card>
        <CardTitle>
          {r.strategy} {Object.entries(r.params).map(([k, v]) => `${k}=${v}`).join(", ")} · {r.timeframe} ·{" "}
          {r.data_start.slice(0, 10)} → {r.data_end.slice(0, 10)} ({r.bars} bars)
        </CardTitle>
        <div className="grid gap-4 lg:grid-cols-2">
          <table className="num text-sm">
            <thead className="text-left text-xs text-muted-foreground">
              <tr>
                <th className="pe-4 font-medium">Metric</th>
                <th className="pe-4 font-medium">Strategy</th>
                <th className="font-medium">Buy &amp; hold</th>
              </tr>
            </thead>
            <tbody>
              {ROWS.map(([label, f]) => (
                <tr key={label}>
                  <td className="pe-4 text-muted-foreground">{label}</td>
                  <td className="pe-4">{f(r.metrics)}</td>
                  <td>{f(r.benchmark)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <ErrorBoundary label="Equity chart">
            <EquityChart points={r.equity} />
          </ErrorBoundary>
        </div>
      </Card>

      {wf && (
        <Card>
          <CardTitle>Walk-forward (in-sample selection → out-of-sample test)</CardTitle>
          {wf.reason ? (
            <p className="text-sm text-muted-foreground">{wf.reason}</p>
          ) : (
            <>
              <p className="num mb-2 text-sm">
                Out-of-sample: return {pct(wf.out_of_sample?.total_return)}, Sharpe{" "}
                {num(wf.out_of_sample?.sharpe.value)} (mean in-sample {num(wf.mean_in_sample_sharpe)}),
                max DD {pct(wf.out_of_sample?.max_drawdown)} · parameters{" "}
                {wf.param_stability ? "stable" : "changed between folds"}
              </p>
              <table className="num text-xs">
                <tbody>
                  {wf.folds.map((f) => (
                    <tr key={f.fold}>
                      <td className="pe-3">#{f.fold}</td>
                      <td className="pe-3 text-muted-foreground">test {f.test[0]} → {f.test[1]}</td>
                      <td className="pe-3">{JSON.stringify(f.params)}</td>
                      <td className="pe-3">IS {num(f.in_sample_sharpe)}</td>
                      <td className={cn((f.out_of_sample_sharpe ?? 0) < 0 && "text-bad")}>
                        OOS {num(f.out_of_sample_sharpe)} ({pct(f.out_of_sample_return)})
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </Card>
      )}

      <Card>
        <CardTitle>By market regime (labels use only past data)</CardTitle>
        <table className="num text-xs">
          <tbody>
            {r.regimes.map((g) => (
              <tr key={g.regime}>
                <td className="pe-4">{g.regime}</td>
                <td className="pe-4 text-muted-foreground">
                  {g.bars} bars ({pct(g.share, 0)})
                </td>
                <td className="pe-4">mean {pct(g.mean_return_annualized)} / yr</td>
                <td>Sharpe {num(g.sharpe)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>

      <details className="text-xs">
        <summary className="cursor-pointer text-muted-foreground">
          Trades ({r.trades.length}), assumptions and reproducibility
        </summary>
        <table className="num mt-2">
          <tbody>
            {[...r.trades].reverse().slice(0, 50).map((t) => (
              <tr key={t.entry_ts}>
                <td className="pe-3">{t.side}</td>
                <td className="pe-3">{t.entry_ts.slice(0, 10)} @ {num(t.entry_price, 4)}</td>
                <td className="pe-3">
                  {t.exit_ts ? `${t.exit_ts.slice(0, 10)} @ ${num(t.exit_price, 4)}` : "open"}
                </td>
                <td className={cn((t.net_return ?? 0) < 0 ? "text-bad" : "text-ok")}>{pct(t.net_return, 2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <ul className="mt-2 list-disc ps-4 text-muted-foreground">
          {r.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
          <li>
            Costs (bps): fee {r.costs.fee_bps}, spread {r.costs.spread_bps}, slippage {r.costs.slippage_bps},
            sell extra {r.costs.sell_extra_bps}, funding/day {r.costs.funding_bps_per_day}. Short allowed:{" "}
            {r.constraints.allow_short ? "yes" : "no"}. Adjusted prices: {r.adjusted ? "yes" : "no"}.
          </li>
          <li>
            Run #{r.id}, code {r.code_version ?? "unknown"}, {r.periods_per_year ?? "no"} periods/yr.
            Signals at close t execute at open t+1.
          </li>
        </ul>
      </details>
    </div>
  );
}

export function BacktestPage() {
  const id = Number(useParams().id);
  const qc = useQueryClient();
  const inst = useQuery({ queryKey: ["instrument", id], queryFn: () => api.instrument(id) });
  const caps = useQuery({ queryKey: ["caps", id], queryFn: () => api.capabilities(id) });
  const strategies = useQuery({ queryKey: ["strategies"], queryFn: api.strategies });
  const defaults = useQuery({ queryKey: ["btDefaults", id], queryFn: () => api.backtestDefaults(id) });
  const history = useQuery({ queryKey: ["backtests", id], queryFn: () => api.backtests(id) });

  const [strategy, setStrategy] = useState("sma_cross");
  const [params, setParams] = useState<Record<string, number | string>>({});
  const [tf, setTf] = useState<Timeframe>("1d");
  const [costs, setCosts] = useState<CostsIn | null>(null);
  const [allowShort, setAllowShort] = useState(false);
  const [walkForward, setWalkForward] = useState(true);
  const [viewId, setViewId] = useState<number | null>(null);

  useEffect(() => {
    if (defaults.data && !costs) setCosts(defaults.data.costs);
  }, [defaults.data, costs]);
  const info = strategies.data?.find((s) => s.name === strategy);
  const merged = { ...(info?.defaults ?? {}), ...params };

  const run = useMutation({
    mutationFn: () =>
      api.runBacktest({ instrument_id: id, timeframe: tf, strategy, params: merged,
        costs: costs as CostsIn, allow_short: allowShort, walk_forward: walkForward }),
    onSuccess: (r) => {
      setViewId(null);
      qc.invalidateQueries({ queryKey: ["backtests", id] });
      qc.setQueryData(["backtest", r.id], r);
    },
  });
  const viewed = useQuery({
    queryKey: ["backtest", viewId],
    queryFn: () => api.backtest(viewId as number),
    enabled: viewId != null,
  });
  const shown = viewId != null ? viewed.data : run.data;
  const canShort = Boolean(defaults.data?.constraints.allow_short);

  return (
    <div className="space-y-4">
      <div className="flex items-baseline justify-between">
        <h1 className="text-lg font-semibold">
          Backtest: <bdi>{inst.data?.symbol ?? "…"}</bdi>
        </h1>
        <Link to={`/instruments/${id}`} className="text-sm text-muted-foreground hover:underline">
          ← back to chart
        </Link>
      </div>

      <Card className="space-y-3">
        <div className="flex flex-wrap items-end gap-3 text-sm">
          <label className="space-y-1">
            <div className="text-xs text-muted-foreground">Strategy</div>
            <Select aria-label="Strategy" value={strategy}
              onChange={(e) => { setStrategy(e.target.value); setParams({}); }}>
              {strategies.data?.map((s) => (
                <option key={s.name} value={s.name}>{s.name}</option>
              ))}
            </Select>
          </label>
          {Object.entries(info?.defaults ?? {}).map(([k, v]) => (
            <label key={k} className="space-y-1">
              <div className="text-xs text-muted-foreground">{k}</div>
              {k === "mode" ? (
                <Select aria-label={k} value={String(merged[k])} onChange={(e) => setParams({ ...params, [k]: e.target.value })}>
                  <option value="long_only">long_only</option>
                  <option value="long_short" disabled={!canShort}>long_short</option>
                </Select>
              ) : (
                <Input aria-label={k} type="number" className="w-20" value={String(merged[k] ?? v)}
                  onChange={(e) => setParams({ ...params, [k]: Number(e.target.value) })} />
              )}
            </label>
          ))}
          {(caps.data?.timeframes.length ?? 0) > 1 && (
            <label className="space-y-1">
              <div className="text-xs text-muted-foreground">Timeframe</div>
              <Select aria-label="Timeframe" value={tf} onChange={(e) => setTf(e.target.value as Timeframe)}>
                {caps.data?.timeframes.map((t) => <option key={t} value={t}>{t}</option>)}
              </Select>
            </label>
          )}
        </div>
        {info && <p className="text-xs text-muted-foreground">{info.description}</p>}

        {costs && (
          <div className="flex flex-wrap items-end gap-3 text-sm">
            {(["fee_bps", "spread_bps", "slippage_bps", "sell_extra_bps", "funding_bps_per_day"] as const).map((k) => (
              <label key={k} className="space-y-1">
                <div className="text-xs text-muted-foreground">{k.replace(/_/g, " ")}</div>
                <Input aria-label={k} type="number" className="w-24" value={costs[k]}
                  onChange={(e) => setCosts({ ...costs, [k]: Number(e.target.value) })} />
              </label>
            ))}
            <label className="flex items-center gap-1 text-xs">
              <input type="checkbox" checked={allowShort && canShort} disabled={!canShort}
                onChange={(e) => setAllowShort(e.target.checked)} />
              allow short{!canShort && " (not permitted for this instrument)"}
            </label>
            <label className="flex items-center gap-1 text-xs">
              <input type="checkbox" checked={walkForward} onChange={(e) => setWalkForward(e.target.checked)} />
              walk-forward validation
            </label>
            <Button onClick={() => run.mutate()} disabled={run.isPending || !costs}>
              {run.isPending ? "Running…" : "Run backtest"}
            </Button>
          </div>
        )}
        {defaults.data && (
          <ul className="list-disc ps-4 text-xs text-muted-foreground">
            {defaults.data.notes.map((n) => <li key={n}>{n}</li>)}
          </ul>
        )}
        {run.error && <p className="text-sm text-bad">{run.error.message}</p>}
      </Card>

      {shown && <Result r={shown} />}

      {(history.data?.length ?? 0) > 0 && (
        <Card>
          <CardTitle>Previous runs</CardTitle>
          <table className="num text-xs">
            <tbody>
              {history.data?.map((h) => (
                <tr key={h.id}>
                  <td className="pe-3">
                    <button type="button" className="hover:underline" onClick={() => setViewId(h.id)}>#{h.id}</button>
                  </td>
                  <td className="pe-3">{h.strategy} {JSON.stringify(h.params)}</td>
                  <td className="pe-3">{h.timeframe}</td>
                  <td className="pe-3">return {pct(h.total_return)}</td>
                  <td className="pe-3">Sharpe {num(h.sharpe)}</td>
                  <td className="pe-3">max DD {pct(h.max_drawdown)}</td>
                  <td className="text-muted-foreground">{h.created_at?.slice(0, 16).replace("T", " ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </div>
  );
}
