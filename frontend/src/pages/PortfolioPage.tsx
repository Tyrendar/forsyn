import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { api, type CointegrationReport, type ConstructResult, type HoldingsResult, type Instrument } from "@/lib/api";
import { fmtNum } from "@/lib/format";
import { cn } from "@/lib/utils";

const pct = (x: number | null | undefined, d = 1) => (x == null ? "–" : `${(x * 100).toFixed(d)}%`);
const CCY = ["USD", "EUR", "IRR"];

function Picker({ onPick }: { onPick: (i: Instrument) => void }) {
  const [q, setQ] = useState("");
  const res = useQuery({ queryKey: ["pick", q], queryFn: () => api.instruments(q), enabled: q.length >= 2 });
  return (
    <div className="space-y-1">
      <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search instruments to add" aria-label="search instruments" />
      {res.data && q.length >= 2 && (
        <div className="max-h-40 overflow-auto rounded-md border text-xs">
          {res.data.items.filter((i) => i.instrument_type !== "option" || q.length > 3).slice(0, 12).map((i) => (
            <button key={i.id} type="button" className="block w-full px-2 py-1 text-start hover:bg-muted"
                    onClick={() => { onPick(i); setQ(""); }}>
              {i.symbol} <span className="text-muted-foreground">· {i.venue.code} · {i.instrument_type} · {i.quote_currency}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function ConstructView({ r }: { r: ConstructResult }) {
  const methods = Object.keys(r.full_sample);
  const assets = r.assets.map((a) => a.symbol);
  return (
    <div className="space-y-3 text-sm">
      <p className="text-xs text-muted-foreground">
        {r.periods} {r.frequency} returns in {r.base_currency} ({r.first.slice(0, 10)} to {r.last.slice(0, 10)}).
      </p>
      <div className="overflow-x-auto">
        <table className="num text-xs" data-testid="weights">
          <thead className="text-muted-foreground">
            <tr><th className="pe-3 text-start">weights (risk share)</th>{assets.map((a) => <th key={a} className="pe-3">{a}</th>)}<th className="pe-3">vol</th></tr>
          </thead>
          <tbody>
            {methods.map((m) => {
              const f = r.full_sample[m];
              return (
                <tr key={m}>
                  <td className="pe-3">{m.replace("_", " ")}</td>
                  {f.available
                    ? assets.map((a) => <td key={a} className="pe-3">{pct(f.weights?.[a])} <span className="text-muted-foreground">({pct(f.risk_contributions?.[a], 0)})</span></td>)
                    : <td colSpan={assets.length} className="text-muted-foreground">{f.reason}</td>}
                  <td className="pe-3">{pct(f.volatility)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {(() => {
        const first = methods.find((m) => r.full_sample[m].available);
        const eps = first ? r.full_sample[first].episodes ?? [] : [];
        return eps.some((e) => e.covered) && (
          <table className="num text-xs" data-testid="episodes">
            <thead className="text-muted-foreground">
              <tr><th className="pe-3 text-start">episode (full-sample weights)</th>
                {methods.filter((m) => r.full_sample[m].available).map((m) => <th key={m} className="pe-3">{m.replace("_", " ")}</th>)}</tr>
            </thead>
            <tbody>
              {eps.map((e, k) => (
                <tr key={e.episode}>
                  <td className="pe-3">{e.episode} <span className="text-muted-foreground">{e.window.join(" to ")}</span></td>
                  {methods.filter((m) => r.full_sample[m].available).map((m) => {
                    const x = r.full_sample[m].episodes?.[k];
                    return <td key={m} className={cn("pe-3", (x?.portfolio ?? 0) < 0 && "text-bad")}>{x?.covered ? pct(x.portfolio) : "not covered"}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        );
      })()}
      {"methods" in r.out_of_sample ? (
        <div className="overflow-x-auto">
          <p className="text-xs text-muted-foreground">
            Out of sample from {r.out_of_sample.start?.slice(0, 10)}: re-estimated on the previous {r.out_of_sample.window} periods,
            rebalanced every {r.out_of_sample.rebalance}, net of costs. VaR/ES {pct(1 - r.level, 0)} tail, one period.
          </p>
          <table className="num text-xs" data-testid="oos">
            <thead className="text-muted-foreground">
              <tr><th className="pe-3 text-start">method</th><th className="pe-3">return/yr</th><th className="pe-3">vol</th><th className="pe-3">Sharpe</th>
                <th className="pe-3">max DD</th><th className="pe-3">turnover</th><th className="pe-3">costs</th>
                <th className="pe-3">VaR hist / param / FHS</th><th className="pe-3">ES hist</th><th className="pe-3 text-start">VaR backtest (hist)</th></tr>
            </thead>
            <tbody>
              {Object.entries(r.out_of_sample.methods).map(([m, v]) => (
                <tr key={m}>
                  <td className="pe-3">{m.replace("_", " ")}</td>
                  {v.available ? (
                    <>
                      <td className={cn("pe-3", (v.annual_return ?? 0) < 0 && "text-bad")}>{pct(v.annual_return)}</td>
                      <td className="pe-3">{pct(v.volatility)}</td>
                      <td className="pe-3">{fmtNum(v.sharpe)}</td>
                      <td className="pe-3">{pct(v.max_drawdown)}</td>
                      <td className="pe-3">{pct(v.avg_turnover)}</td>
                      <td className="pe-3">{pct(v.costs_paid, 2)}</td>
                      <td className="pe-3">{["historical", "parametric", "filtered_historical"].map((k) => {
                        const x = v.risk?.var_es[k];
                        return x?.available ? pct(x.var, 2) : "–";
                      }).join(" / ")}</td>
                      <td className="pe-3">{v.risk?.var_es.historical?.available ? pct(v.risk.var_es.historical.es, 2) : "–"}</td>
                      <td className="text-xs">{(() => {
                        const b = v.risk?.backtests.historical;
                        if (!b?.available) return <span className="text-muted-foreground">{b?.reason}</span>;
                        return <span className={cn(b.kupiec.p < 0.05 && "text-bad")}>{b.exceptions} vs {fmtNum(b.expected)} expected, Kupiec p {b.kupiec.p.toFixed(3)}</span>;
                      })()}</td>
                    </>
                  ) : <td colSpan={9} className="text-muted-foreground">{v.reason}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="text-sm text-muted-foreground">Out of sample: {"reason" in r.out_of_sample && r.out_of_sample.reason}</p>}
      <ul className="list-disc ps-4 text-xs text-muted-foreground">
        {r.assets.filter((a) => a.fx.length).map((a) => <li key={a.symbol}>{a.symbol}: {a.fx.join("; ")}</li>)}
        {r.notes.map((n) => <li key={n}>{n}</li>)}
      </ul>
    </div>
  );
}

function HoldingsView({ r }: { r: HoldingsResult }) {
  const sc = r.scenarios;
  return (
    <div className="space-y-3 text-sm">
      <table className="num text-xs" data-testid="holdings">
        <thead className="text-muted-foreground">
          <tr><th className="pe-3 text-start">position</th><th className="pe-3">qty</th><th className="pe-3">price</th>
            <th className="pe-3">value ({r.base})</th><th className="pe-3">delta exposure</th><th className="pe-3 text-start">priced at</th></tr>
        </thead>
        <tbody>
          {r.holdings.map((h) => (
            <tr key={h.id}>
              <td className="pe-3">{h.symbol}</td><td className="pe-3">{fmtNum(h.qty)}</td><td className="pe-3">{fmtNum(h.price)} {h.currency}</td>
              <td className="pe-3">{fmtNum(h.value)}</td><td className="pe-3">{fmtNum(h.delta_exposure)}</td>
              <td className="text-muted-foreground">{h.price_basis}{h.model ? ` · ${h.model}, IV ${pct(h.sigma)}` : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="text-xs">
        Total {fmtNum(r.total_value)} {r.base} · gross delta exposure {fmtNum(r.gross_delta_exposure)} · largest name{" "}
        {r.concentration[0]?.factor} {pct(r.concentration[0]?.share_of_gross)}
      </p>
      {sc.available ? (
        <p className="text-xs" data-testid="holdings-var">
          {pct(r.level, 0)} one-{sc.frequency === "weekly" ? "week" : "day"} VaR {fmtNum(sc.var)} ({pct(sc.var_pct_of_value)}), ES {fmtNum(sc.es)}{" "}
          {r.base} · {sc.method} over {sc.periods} periods · worst {sc.worst.map((w) => `${w.date.slice(0, 10)} ${fmtNum(w.pnl)}`).join(", ")}
        </p>
      ) : <p className="text-xs text-muted-foreground">Scenarios unavailable: {sc.reason}</p>}
      {r.user_shock && <p className="text-xs">Your shock: P&L {fmtNum(r.user_shock.total)} {r.base} ({r.user_shock.positions.map((p) => `${p.symbol} ${fmtNum(p.pnl)}`).join(", ")})</p>}
      <ul className="list-disc ps-4 text-xs text-muted-foreground">
        {r.episodes.map((e) => <li key={e.episode}>{e.episode}: {e.covered ? `${fmtNum(e.pnl)} ${r.base}` : "not covered by the data"}</li>)}
        {r.fx.map((n) => <li key={n}>{n}</li>)}
      </ul>
    </div>
  );
}

function CointegrationView({ r }: { r: CointegrationReport }) {
  if (!r.available) return <p className="text-sm text-muted-foreground">Cointegration: {r.reason}</p>;
  return (
    <div className="space-y-2 text-sm">
      <table className="num text-xs" data-testid="coint">
        <thead className="text-muted-foreground">
          <tr><th className="pe-3 text-start">pair (y ~ x)</th><th className="pe-3">EG p</th><th className="pe-3">BH p</th>
            <th className="pe-3">hedge</th><th className="pe-3">half-life</th><th className="pe-3">z now</th>
            <th className="pe-3">hold-out ADF p</th><th className="pe-3 text-start">credible</th></tr>
        </thead>
        <tbody>
          {r.pairs.map((p) => (
            <tr key={`${p.y}-${p.x}`}>
              <td className="pe-3">{p.y} ~ {p.x}</td><td className="pe-3">{p.p.toFixed(4)}</td><td className="pe-3">{p.p_bh.toFixed(4)}</td>
              <td className="pe-3">{fmtNum(p.hedge_ratio)}</td>
              <td className="pe-3">{p.half_life == null ? "–" : `${fmtNum(p.half_life)} ${r.frequency === "weekly" ? "wk" : "d"}`}</td>
              <td className="pe-3">{fmtNum(p.z_now)}</td><td className="pe-3">{p.holdout.adf_p.toFixed(3)}</td>
              <td className={cn(p.credible ? "text-ok" : "text-muted-foreground")}>{p.credible ? "yes" : "no"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="text-xs text-muted-foreground">
        {r.tests} pair tests on {r.n} {r.frequency} log prices in {r.base_currency}
        {r.johansen && ` · Johansen rank ${r.johansen.rank_trace} (trace), ${r.johansen.rank_max_eig} (max eigenvalue)`}.
        Credible = Benjamini-Hochberg p &lt; 0.05 and the hedge ratio from the first 70% still gives a stationary spread on the last 30%.
      </p>
    </div>
  );
}

/** Portfolio construction (weights compared out of sample) and holdings risk (full repricing). */
export function PortfolioPage() {
  const [assets, setAssets] = useState<Instrument[]>([]);
  const [base, setBase] = useState("USD");
  const [cap, setCap] = useState("");
  const [aversion, setAversion] = useState("");
  const [pos, setPos] = useState<{ inst: Instrument; qty: string; shock: string }[]>([]);
  const [paper, setPaper] = useState(true);
  const [volShift, setVolShift] = useState("");
  const build = useMutation({ mutationFn: api.portfolioConstruct });
  const risk = useMutation({ mutationFn: api.portfolioHoldings });
  const coint = useMutation({
    mutationFn: () => api.runExperiment<CointegrationReport>("cointegration", {
      instrument_ids: assets.map((a) => a.id), base_currency: base }),
  });
  return (
    <div className="space-y-4">
      <Card className="space-y-3">
        <CardTitle>Construct a portfolio</CardTitle>
        <Picker onPick={(i) => !assets.some((a) => a.id === i.id) && setAssets([...assets, i])} />
        <div className="flex flex-wrap gap-2 text-xs">
          {assets.map((a) => (
            <button key={a.id} type="button" className="rounded border px-2 py-0.5 hover:bg-muted" onClick={() => setAssets(assets.filter((x) => x.id !== a.id))}>
              {a.symbol} ✕
            </button>
          ))}
        </div>
        <div className="flex flex-wrap items-end gap-2 text-xs">
          <label className="space-y-1"><div className="text-muted-foreground">base currency</div>
            <Select value={base} onChange={(e) => setBase(e.target.value)} aria-label="base currency">{CCY.map((c) => <option key={c}>{c}</option>)}</Select></label>
          <label className="w-28 space-y-1"><div className="text-muted-foreground">max weight %</div>
            <Input value={cap} onChange={(e) => setCap(e.target.value)} placeholder="none" aria-label="max weight" /></label>
          <label className="w-36 space-y-1"><div className="text-muted-foreground">risk aversion (mean-var.)</div>
            <Input value={aversion} onChange={(e) => setAversion(e.target.value)} placeholder="not used" aria-label="risk aversion" /></label>
          <Button disabled={assets.length < 2 || build.isPending} onClick={() => build.mutate({
            instrument_ids: assets.map((a) => a.id), base_currency: base,
            max_weight: cap ? Number(cap) / 100 : null,
            risk_aversion: aversion ? Number(aversion) : null,
            methods: ["equal", "inverse_vol", "min_variance", "risk_parity", ...(aversion ? ["mean_variance"] : [])],
          })}>{build.isPending ? "Computing…" : "Compare methods"}</Button>
          <Button variant="outline" disabled={assets.length < 2 || coint.isPending} onClick={() => coint.mutate()}>
            {coint.isPending ? "Testing…" : "Test cointegration"}
          </Button>
        </div>
        {coint.error && <p className="text-sm text-bad">{coint.error.message}</p>}
        {coint.data?.result && <CointegrationView r={coint.data.result} />}
        {build.error && <p className="text-sm text-bad">{build.error.message}</p>}
        {build.data && <ConstructView r={build.data} />}
      </Card>
      <Card className="space-y-3">
        <CardTitle>Holdings risk</CardTitle>
        <Picker onPick={(i) => !pos.some((p) => p.inst.id === i.id) && setPos([...pos, { inst: i, qty: "", shock: "" }])} />
        {pos.map((p, k) => (
          <div key={p.inst.id} className="flex flex-wrap items-center gap-2 text-xs">
            <span className="w-40 truncate">{p.inst.symbol}</span>
            <Input className="w-32" value={p.qty} placeholder="quantity (− short)" aria-label={`quantity ${p.inst.symbol}`}
                   onChange={(e) => setPos(pos.map((x, j) => (j === k ? { ...x, qty: e.target.value } : x)))} />
            <Input className="w-28" value={p.shock} placeholder="shock %" aria-label={`shock ${p.inst.symbol}`}
                   onChange={(e) => setPos(pos.map((x, j) => (j === k ? { ...x, shock: e.target.value } : x)))} />
            <button type="button" className="text-muted-foreground" onClick={() => setPos(pos.filter((_, j) => j !== k))}>remove</button>
          </div>
        ))}
        <div className="flex flex-wrap items-end gap-3 text-xs">
          <label className="flex items-center gap-2"><input type="checkbox" checked={paper} onChange={(e) => setPaper(e.target.checked)} />include open paper positions</label>
          <label className="w-32 space-y-1"><div className="text-muted-foreground">option vol shift (pts)</div>
            <Input value={volShift} onChange={(e) => setVolShift(e.target.value)} placeholder="0" aria-label="vol shift" /></label>
          <Button disabled={risk.isPending} onClick={() => risk.mutate({
            positions: pos.filter((p) => Number(p.qty)).map((p) => ({ instrument_id: p.inst.id, qty: Number(p.qty) })),
            include_paper: paper, base_currency: base,
            shocks: Object.fromEntries(pos.filter((p) => p.shock).map((p) => [p.inst.id, Number(p.shock) / 100])),
            vol_shift: volShift ? Number(volShift) / 100 : 0,
          })}>{risk.isPending ? "Repricing…" : "Measure risk"}</Button>
        </div>
        {risk.error && <p className="text-sm text-bad">{risk.error.message}</p>}
        {risk.data && <HoldingsView r={risk.data} />}
      </Card>
    </div>
  );
}
