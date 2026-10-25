import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { api, type StrategyIn, type StrategyResult } from "@/lib/api";
import { fmtCompact, fmtNum } from "@/lib/format";
import { cn } from "@/lib/utils";

const W = 520;
const H = 200;
const PAD = 34;
const pct = (x: number | null | undefined, d = 1) => (x == null ? "–" : `${(x * 100).toFixed(d)}%`);
const tone = (x: number) => (x > 0 ? "text-ok" : x < 0 ? "text-bad" : "");

/** P&L against the underlying price: at the first expiry and today (model value at midpoint IVs). */
function PnlChart({ c, spot, breakevens }: {
  c: NonNullable<StrategyResult["value"]["chart"]>; spot: number; breakevens: number[];
}) {
  const ys = [...c.at_expiry, ...(c.today ?? []), 0];
  const [x0, x1] = [c.spot[0], c.spot[c.spot.length - 1]];
  const [y0, y1] = [Math.min(...ys), Math.max(...ys)];
  const sx = (x: number) => PAD + ((x - x0) / (x1 - x0 || 1)) * (W - 2 * PAD);
  const sy = (y: number) => H - PAD - ((y - y0) / (y1 - y0 || 1)) * (H - 2 * PAD);
  const line = (v: number[]) => v.map((y, i) => `${sx(c.spot[i])},${sy(y)}`).join(" ");
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full max-w-xl text-muted-foreground" data-testid="pnl-chart"
         role="img" aria-label="Strategy P&L against the underlying price">
      <line x1={PAD} y1={sy(0)} x2={W - PAD} y2={sy(0)} stroke="currentColor" strokeWidth="0.5" />
      <line x1={sx(spot)} y1={PAD} x2={sx(spot)} y2={H - PAD} stroke="currentColor" strokeDasharray="3 3" strokeWidth="0.5" />
      {breakevens.filter((b) => b >= x0 && b <= x1).map((b) => (
        <circle key={b} cx={sx(b)} cy={sy(0)} r="3" fill="currentColor" />
      ))}
      <polyline fill="none" stroke="var(--color-primary, #3b82f6)" strokeWidth="1.8" points={line(c.at_expiry)} />
      {c.today && <polyline fill="none" stroke="currentColor" strokeWidth="1" strokeDasharray="4 3" points={line(c.today)} />}
      <text x={PAD} y={H - 10} fontSize="9" fill="currentColor">{fmtNum(x0)}</text>
      <text x={W - PAD} y={H - 10} fontSize="9" fill="currentColor" textAnchor="end">{fmtNum(x1)}</text>
      <text x={sx(spot)} y={H - 10} fontSize="9" fill="currentColor" textAnchor="middle">spot {fmtNum(spot)}</text>
      <text x={2} y={PAD - 8} fontSize="9" fill="currentColor">{fmtCompact(y1)}</text>
      <text x={2} y={H - PAD} fontSize="9" fill="currentColor">{fmtCompact(y0)}</text>
    </svg>
  );
}

function Result({ r }: { r: StrategyResult }) {
  const v = r.value;
  const e = v.expiry;
  const sc = v.scenarios;
  const sessions = v.limits?.sessions_needed_per_shock;
  return (
    <div className="space-y-3 text-sm">
      <p>
        Status <b className={cn(r.status === "unavailable" && "text-bad", r.status === "indicative" && "text-warn")}>{r.status}</b>
        {r.reason && <span className="text-bad"> · {r.reason}</span>}
      </p>
      <table className="num text-xs">
        <thead className="text-muted-foreground">
          <tr><th className="pe-3 text-start">leg</th><th className="pe-3">qty</th><th className="pe-3">entry</th>
            <th className="pe-3">IV</th><th className="pe-3">if American</th></tr>
        </thead>
        <tbody>
          {v.legs.map((l) => (
            <tr key={`${l.symbol}-${l.qty}`}>
              <td className={cn("pe-3", l.right === "call" ? "text-ok" : l.right === "put" ? "text-bad" : "")}>{l.symbol}</td>
              <td className="pe-3">{l.qty > 0 ? `+${l.qty}` : l.qty}</td>
              <td className="pe-3">{fmtNum(l.entry)} {l.entry_basis && <span className="text-muted-foreground">({l.entry_basis})</span>}</td>
              <td className="pe-3">{pct(l.sigma)}</td>
              <td className="pe-3">{l.american_premium == null ? "–" : `+${fmtNum(l.american_premium)}`}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {v.premium && e && (
        <div className="grid gap-x-6 gap-y-1 text-xs sm:grid-cols-2">
          <div>Net option premium: <b className={tone(v.premium.net_option_premium)}>{fmtNum(v.premium.net_option_premium)}</b> ({v.premium.type}) · fees {fmtNum(v.premium.fees)}</div>
          <div>Entry cost (all legs): {fmtNum(v.premium.entry_cost)}</div>
          <div>Max profit: <b className="text-ok">{e.unbounded_profit ? "unbounded" : fmtNum(e.max_profit)}</b> · max loss: <b className="text-bad">{e.unbounded_loss ? "unbounded" : fmtNum(e.max_loss)}</b></div>
          <div>Breakevens at expiry: {e.breakevens.length ? e.breakevens.map(fmtNum).join(", ") : "none"}</div>
          <div className="text-muted-foreground sm:col-span-2">Expiry profile: {e.basis}</div>
        </div>
      )}
      {v.chart && v.spot != null && e && (
        <div>
          <div className="text-xs text-muted-foreground">P&L at the first expiry (solid) and today at midpoint IVs (dashed); dots are breakevens</div>
          <PnlChart c={v.chart} spot={v.spot} breakevens={e.breakevens} />
        </div>
      )}
      {v.greeks && (
        <p className="text-xs">
          <span className="text-muted-foreground">Position Greeks: </span>
          delta {fmtNum(v.greeks.delta_units)} units ({fmtNum(v.greeks.delta_value_per_1pct)} per 1% move) ·
          gamma P&L per 1% {fmtNum(v.greeks.gamma_pnl_per_1pct)} · vega {fmtNum(v.greeks.vega_per_vol_point)} per vol point ·
          theta {fmtNum(v.greeks.theta_per_day)} per day
        </p>
      )}
      {sc && (
        <div className="overflow-x-auto">
          <table className="num text-xs" data-testid="scenario-table">
            <thead className="text-muted-foreground">
              <tr>
                <th className="pe-3 text-start">day · vol</th>
                {sc.spot_shocks.map((s) => <th key={s} className="pe-2">{s > 0 ? "+" : ""}{(s * 100).toFixed(0)}%</th>)}
              </tr>
              {sessions && (
                <tr>
                  <th className="pe-3 text-start font-normal">sessions at the band</th>
                  {sessions.map((n, i) => <th key={sc.spot_shocks[i]} className="pe-2 font-normal">{n}</th>)}
                </tr>
              )}
            </thead>
            <tbody>
              {sc.rows.map((row) => (
                <tr key={`${row.day}-${row.vol_shift}`}>
                  <td className="pe-3">d{row.day} · {row.vol_shift > 0 ? "+" : ""}{(row.vol_shift * 100).toFixed(0)}</td>
                  {row.pnl.map((p, i) => <td key={sc.spot_shocks[i]} className={cn("pe-2", tone(p))}>{fmtCompact(p)}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {v.limits && (
        <p className="text-xs text-muted-foreground">
          {v.limits.checked
            ? `Daily band of the underlying ${fmtNum(v.limits.underlying_band?.min)}–${fmtNum(v.limits.underlying_band?.max)} (±${pct(v.limits.band_pct)}): larger moves take several sessions.`
            : `Price bands not checked: ${v.limits.reason}`}
        </p>
      )}
      <ul className="list-disc ps-4 text-xs text-muted-foreground">
        {[...r.warnings, ...r.assumptions].map((w) => <li key={w}>{w}</li>)}
      </ul>
    </div>
  );
}

/** Multi-leg strategies on the listed options of an underlying. Computation is server-side. */
export function StrategyPanel({ id }: { id: number }) {
  const templates = useQuery({ queryKey: ["strategy-templates"], queryFn: api.strategyTemplates, staleTime: Infinity });
  const chain = useQuery({ queryKey: ["option-chain", id], queryFn: () => api.optionChain(id) });
  const [name, setName] = useState("bull_call_spread");
  const [expiries, setExpiries] = useState<string[]>([]);
  const [strikes, setStrikes] = useState<number[]>([]);
  const [qty, setQty] = useState("1");
  const [direction, setDirection] = useState<"long" | "short">("long");
  const [basis, setBasis] = useState<"executable" | "mid">("executable");
  const [fee, setFee] = useState("");
  const t = templates.data?.[name];
  const rows = chain.data?.contracts ?? [];
  const allExpiries = useMemo(() => [...new Set(rows.map((r) => r.expiry))].sort(), [rows]);
  const strikesFor = (exp: string | undefined) =>
    [...new Set(rows.filter((r) => r.expiry === exp).map((r) => r.strike))].sort((a, b) => a - b);
  const available = strikesFor(expiries[0]);
  const spot = rows.find((r) => r.spot)?.spot;

  // defaults: the nearest expiries and strikes around the spot
  useEffect(() => {
    if (!t || !allExpiries.length) return;
    const exps = allExpiries.slice(0, t.expiries);
    const ks = strikesFor(exps[0]);
    const atm = spot ? ks.reduce((b, k, i) => (Math.abs(k - spot) < Math.abs(ks[b] - spot) ? i : b), 0) : 0;
    const start = Math.max(0, Math.min(atm - Math.floor((t.strikes - 1) / 2), ks.length - t.strikes));
    setExpiries(exps);
    setStrikes(ks.slice(start, start + t.strikes));
  }, [name, t, allExpiries.length, spot]);

  const run = useMutation({
    mutationFn: (body: StrategyIn) => api.analyzeStrategy(id, body),
  });
  if (!rows.length) return null;
  const submit = () =>
    run.mutate({
      template: name, strikes, expiries, qty: Number(qty) || 1, direction, basis,
      option_fee_bps: fee === "" ? null : Number(fee), check_limits: true,
    });
  return (
    <Card className="space-y-3">
      <CardTitle>Option strategies</CardTitle>
      <div className="flex flex-wrap items-end gap-2 text-xs">
        <label className="space-y-1">
          <div className="text-muted-foreground">template</div>
          <Select value={name} onChange={(e) => setName(e.target.value)} aria-label="template">
            {Object.keys(templates.data ?? {}).map((n) => <option key={n} value={n}>{n.replaceAll("_", " ")}</option>)}
          </Select>
        </label>
        {expiries.map((x, i) => (
          <label key={`e${i}`} className="space-y-1">
            <div className="text-muted-foreground">expiry {i + 1}</div>
            <Select value={x} aria-label={`expiry ${i + 1}`}
                    onChange={(e) => setExpiries(expiries.map((y, j) => (j === i ? e.target.value : y)))}>
              {allExpiries.map((d) => <option key={d} value={d}>{d}</option>)}
            </Select>
          </label>
        ))}
        {strikes.map((k, i) => (
          <label key={`k${i}`} className="space-y-1">
            <div className="text-muted-foreground">strike {i + 1}</div>
            <Select value={k} aria-label={`strike ${i + 1}`}
                    onChange={(e) => setStrikes(strikes.map((y, j) => (j === i ? Number(e.target.value) : y)))}>
              {available.map((s) => <option key={s} value={s}>{fmtNum(s)}</option>)}
            </Select>
          </label>
        ))}
        <label className="w-20 space-y-1">
          <div className="text-muted-foreground">contracts</div>
          <Input value={qty} onChange={(e) => setQty(e.target.value)} inputMode="numeric" aria-label="contracts" />
        </label>
        <label className="space-y-1">
          <div className="text-muted-foreground">direction</div>
          <Select value={direction} onChange={(e) => setDirection(e.target.value as "long" | "short")} aria-label="direction">
            <option value="long">as listed</option><option value="short">reversed</option>
          </Select>
        </label>
        <label className="space-y-1">
          <div className="text-muted-foreground">prices</div>
          <Select value={basis} onChange={(e) => setBasis(e.target.value as "executable" | "mid")} aria-label="price basis">
            <option value="executable">executable (ask/bid)</option><option value="mid">midpoint (indicative)</option>
          </Select>
        </label>
        <label className="w-28 space-y-1">
          <div className="text-muted-foreground">option fee bps</div>
          <Input value={fee} onChange={(e) => setFee(e.target.value)} placeholder="not modelled" aria-label="option fee bps" />
        </label>
        <Button onClick={submit} disabled={run.isPending || !strikes.length}>
          {run.isPending ? "Analysing…" : "Analyse"}
        </Button>
      </div>
      {run.error && <p className="text-sm text-bad">{run.error.message}</p>}
      {run.data && <Result r={run.data} />}
    </Card>
  );
}
