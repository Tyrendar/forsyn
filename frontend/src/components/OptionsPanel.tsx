import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { api, type ChainRow, type VolExpiry, type VolReport } from "@/lib/api";
import { fmtNum } from "@/lib/format";
import { cn } from "@/lib/utils";

const pct = (x: number | null | undefined, d = 1) => (x == null ? "–" : `${(x * 100).toFixed(d)}%`);
const W = 320;
const H = 160;
const PAD = 28;

/** Tiny SVG scatter/line chart; axes are labelled with the data range only. */
function MiniChart({
  points, line, xLabel, yLabel, fmtX, testId,
}: {
  points: { x: number; y: number }[];
  line?: { x: number; y: number }[];
  xLabel: string;
  yLabel: string;
  fmtX: (x: number) => string;
  testId: string;
}) {
  const all = [...points, ...(line ?? [])];
  if (!all.length) return null;
  const xs = all.map((p) => p.x);
  const ys = all.map((p) => p.y);
  const [x0, x1] = [Math.min(...xs), Math.max(...xs)];
  const [y0, y1] = [Math.min(...ys), Math.max(...ys)];
  const sx = (x: number) => PAD + ((x - x0) / (x1 - x0 || 1)) * (W - 2 * PAD);
  const sy = (y: number) => H - PAD - ((y - y0) / (y1 - y0 || 1)) * (H - 2 * PAD);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full max-w-sm text-muted-foreground" data-testid={testId}
         role="img" aria-label={`${yLabel} against ${xLabel}`}>
      <line x1={PAD} y1={H - PAD} x2={W - PAD} y2={H - PAD} stroke="currentColor" strokeWidth="0.5" />
      <line x1={PAD} y1={PAD} x2={PAD} y2={H - PAD} stroke="currentColor" strokeWidth="0.5" />
      <text x={PAD} y={H - 8} fontSize="9" fill="currentColor">{fmtX(x0)}</text>
      <text x={W - PAD} y={H - 8} fontSize="9" fill="currentColor" textAnchor="end">{fmtX(x1)}</text>
      <text x={W / 2} y={H - 8} fontSize="9" fill="currentColor" textAnchor="middle">{xLabel}</text>
      <text x={2} y={PAD - 6} fontSize="9" fill="currentColor">{yLabel} {pct(y1, 0)}</text>
      <text x={2} y={H - PAD} fontSize="9" fill="currentColor">{pct(y0, 0)}</text>
      {line && line.length > 1 && (
        <polyline fill="none" stroke="var(--color-primary, #3b82f6)" strokeWidth="1.5"
                  points={line.map((p) => `${sx(p.x)},${sy(p.y)}`).join(" ")} />
      )}
      {points.map((p) => (
        <circle key={`${p.x}-${p.y}`} cx={sx(p.x)} cy={sy(p.y)} r="3" fill="currentColor" />
      ))}
    </svg>
  );
}

const SVI_TONE: Record<string, string> = { fitted: "text-ok", rejected: "text-warn" };

function ExpiryRow({ e, selected, onSelect }: { e: VolExpiry; selected: boolean; onSelect: () => void }) {
  return (
    <tr className={cn("cursor-pointer", selected && "bg-muted")} onClick={onSelect}>
      <td className="pe-3">{e.expiry} ({e.days}d)</td>
      <td className="pe-3">{e.smile.n}</td>
      <td className="pe-3">{pct(e.smile.atm_iv)}</td>
      <td className="pe-3">
        {e.realized.available ? `${pct(e.realized.close_to_close)} (${e.realized.window_days}d)` : "–"}
      </td>
      <td className="pe-3">{pct(e.atm_iv_minus_realized)}</td>
      <td className="pe-3">{e.smile.skew_slope == null ? "–" : fmtNum(e.smile.skew_slope)}</td>
      <td className="pe-3">{e.smile.rr25 == null ? "–" : `${pct(e.smile.rr25)} / ${pct(e.smile.bf25)}`}</td>
      <td className={cn("pe-3", SVI_TONE[e.svi.status] ?? "text-muted-foreground")} title={e.svi.reason ?? e.svi.flags?.join(", ")}>
        {e.svi.status.replace("_", " ")}
        {e.svi.rmse_iv != null && ` (${pct(e.svi.rmse_iv)})`}
      </td>
    </tr>
  );
}

function ChainTable({ rows }: { rows: ChainRow[] }) {
  return (
    <table className="num mt-1 text-xs">
      <thead className="text-muted-foreground">
        <tr>
          <th className="pe-3 text-start">contract</th><th className="pe-3">strike</th>
          <th className="pe-3">bid / ask</th><th className="pe-3">IV bid / mid / ask</th>
          <th className="pe-3">delta / contract</th>
          <th className="pe-3" title="Extra value if the contract were American (the exercise style is unverified)">
            if American
          </th>
          <th className="pe-3 text-start">flags</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.id}>
            <td className={cn("pe-3", r.right === "call" ? "text-ok" : "text-bad")}>{r.symbol}</td>
            <td className="pe-3">{fmtNum(r.strike)}</td>
            <td className="pe-3">{fmtNum(r.quotes?.bid)} / {fmtNum(r.quotes?.ask)}</td>
            <td className="pe-3">{pct(r.iv.bid)} / {pct(r.iv.mid)} / {pct(r.iv.ask)}</td>
            <td className="pe-3">{fmtNum(r.greeks_per_contract?.delta)}</td>
            <td className="pe-3">{r.american_premium == null ? "–" : `+${fmtNum(r.american_premium)}`}</td>
            <td className="text-muted-foreground">{(r.quote_flags ?? []).join(", ")}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Listed options of an underlying: smiles, term structure, realized vs implied, IV history.
 *  Everything is computed by the backend; this only displays it. */
export function OptionsPanel({ id }: { id: number }) {
  const qc = useQueryClient();
  const vol = useQuery({ queryKey: ["option-vol", id], queryFn: () => api.optionVolatility(id) });
  const [sel, setSel] = useState(0);
  const [showChain, setShowChain] = useState(false);
  const chain = useQuery({ queryKey: ["option-chain", id], queryFn: () => api.optionChain(id), enabled: showChain });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["option-vol", id] });
    qc.invalidateQueries({ queryKey: ["option-chain", id] });
  };
  const sync = useMutation({ mutationFn: api.syncOptions, onSuccess: refresh });
  // the history load also stores the underlying's daily bars: refresh the whole page
  const hist = useMutation({ mutationFn: () => api.optionHistory(id), onSuccess: () => qc.invalidateQueries() });
  const v: VolReport | undefined = vol.data;
  const e = v?.expiries[sel];
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <CardTitle>Options and volatility</CardTitle>
        <div className="flex gap-2">
          <Button variant="outline" disabled={sync.isPending} onClick={() => sync.mutate()}>
            {sync.isPending ? "Syncing…" : "Sync option quotes"}
          </Button>
          <Button variant="outline" disabled={hist.isPending} onClick={() => hist.mutate()}
                  title="Downloads daily bars of every live contract: about one second per contract">
            {hist.isPending ? "Loading history…" : "Load IV history"}
          </Button>
        </div>
      </div>
      {(sync.error || hist.error) && (
        <p className="text-sm text-bad">{(sync.error ?? hist.error)?.message}</p>
      )}
      {vol.isLoading && <p className="text-sm text-muted-foreground">Computing…</p>}
      {vol.error && <p className="text-sm text-bad">Volatility analysis failed: {vol.error.message}</p>}
      {v && v.expiries.length === 0 && (
        <p className="text-sm text-muted-foreground">No live option contracts stored for this instrument.</p>
      )}
      {v && v.expiries.length > 0 && (
        <>
          <p className="text-xs text-muted-foreground">
            Valued at {v.as_of.slice(0, 16).replace("T", " ")} UTC from the latest quote snapshot · rate {v.rate_curve.curve ?? "unavailable"}{" "}
            ({v.rate_curve.kind ?? v.rate_curve.reason}) · smile strikes need converged bid and ask IVs within 25 vol points
          </p>
          <table className="num text-xs">
            <thead className="text-muted-foreground">
              <tr>
                <th className="pe-3 text-start">expiry</th><th className="pe-3">strikes</th>
                <th className="pe-3">ATM IV</th><th className="pe-3">realized (window)</th>
                <th className="pe-3">IV − RV</th><th className="pe-3">skew dIV/dk</th>
                <th className="pe-3">RR25 / BF25</th><th className="pe-3">SVI (RMSE)</th>
              </tr>
            </thead>
            <tbody>
              {v.expiries.map((x, i) => (
                <ExpiryRow key={x.expiry} e={x} selected={i === sel} onSelect={() => setSel(i)} />
              ))}
            </tbody>
          </table>
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <div className="text-xs text-muted-foreground">
                Smile {e?.expiry}: quote IVs (dots){e?.svi.status === "fitted" ? " and SVI fit (line)" : ""}
              </div>
              {e && e.smile.points.length > 0 ? (
                <MiniChart testId="smile-chart" xLabel="ln(K/F)" yLabel="IV" fmtX={(x) => x.toFixed(2)}
                           points={e.smile.points.map((p) => ({ x: p.k, y: p.iv }))}
                           line={e.svi.status === "fitted" ? e.svi.fitted_iv?.map((p) => ({ x: p.k, y: p.iv })) : undefined} />
              ) : (
                <p className="text-xs text-muted-foreground">No strike passes the quote-quality rule.</p>
              )}
            </div>
            <div>
              <div className="text-xs text-muted-foreground">
                Term structure: {v.term_structure.shape ?? v.term_structure.reason}
                {v.term_structure.total_variance_increasing === false && " · total variance decreases (calendar check failed)"}
              </div>
              <MiniChart testId="term-chart" xLabel="days" yLabel="ATM IV" fmtX={(x) => x.toFixed(0)}
                         points={v.expiries.filter((x) => x.smile.atm_iv).map((x) => ({ x: x.days, y: x.smile.atm_iv as number }))} />
            </div>
          </div>
          <p className="text-xs">
            <span className="text-muted-foreground">IV history (close-based, varying tenor): </span>
            {v.iv_stats.available
              ? `current ${pct(v.iv_stats.current)} · rank ${fmtNum(v.iv_stats.rank)} · percentile ${fmtNum(v.iv_stats.percentile)} · range ${pct(v.iv_stats.min)}–${pct(v.iv_stats.max)} over ${v.iv_stats.n} days`
              : v.iv_stats.reason}
          </p>
          <details className="text-xs" onToggle={(ev) => setShowChain((ev.target as HTMLDetailsElement).open)}>
            <summary className="cursor-pointer text-muted-foreground">Chain with quotes, IVs and flags</summary>
            {chain.isLoading && <p className="text-muted-foreground">Loading…</p>}
            {chain.data && <ChainTable rows={chain.data.contracts.filter((r) => r.expiry === e?.expiry)} />}
          </details>
          <ul className="list-disc ps-4 text-xs text-muted-foreground">
            {v.notes.map((n) => <li key={n}>{n}</li>)}
          </ul>
        </>
      )}
    </Card>
  );
}
