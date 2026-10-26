import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { fmtCompact, fmtNum } from "@/lib/format";
import { cn } from "@/lib/utils";

const bp = (x: number | null | undefined) => (x == null ? "–" : `${(x * 1e4).toFixed(2)} bp`);
const pct = (x: number | null | undefined) => (x == null ? "–" : `${(x * 100).toFixed(2)}%`);
const W = 520;
const H = 120;

function FundingBars({ series }: { series: { ts: string; rate: number }[] }) {
  if (series.length < 2) return null;
  const m = Math.max(...series.map((s) => Math.abs(s.rate))) || 1;
  const bw = W / series.length;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full max-w-xl text-muted-foreground" data-testid="funding-chart"
         role="img" aria-label="Funding rate per settlement">
      <line x1={0} y1={H / 2} x2={W} y2={H / 2} stroke="currentColor" strokeWidth="0.5" />
      {series.map((s, i) => {
        const h = (Math.abs(s.rate) / m) * (H / 2 - 4);
        return <rect key={s.ts} x={i * bw} y={s.rate >= 0 ? H / 2 - h : H / 2} width={Math.max(bw - 0.5, 0.5)} height={h}
                     className={s.rate >= 0 ? "fill-bad" : "fill-ok"} />;
      })}
      <text x={2} y={10} fontSize="9" fill="currentColor">{bp(m)}</text>
      <text x={2} y={H - 2} fontSize="9" fill="currentColor">{bp(-m)}</text>
    </svg>
  );
}

/** KuCoin perpetual: funding history, mark/index/open interest, basis vs spot. */
export function PerpetualPanel({ id }: { id: number }) {
  const qc = useQueryClient();
  const rep = useQuery({ queryKey: ["perpetual", id], queryFn: () => api.perpetual(id) });
  const sync = useMutation({ mutationFn: () => api.syncPerpetual(id), onSuccess: () => qc.invalidateQueries() });
  const r = rep.data;
  const f = r?.funding;
  const failed = sync.data ? Object.entries(sync.data).filter(([, v]) => v && typeof v === "object" && "error" in v) : [];
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <CardTitle>Perpetual funding and basis</CardTitle>
        <Button variant="outline" disabled={sync.isPending} onClick={() => sync.mutate()}>
          {sync.isPending ? "Syncing…" : "Sync from KuCoin"}
        </Button>
      </div>
      {sync.error && <p className="text-sm text-bad">{sync.error.message}</p>}
      {failed.map(([k, v]) => <p key={k} className="text-sm text-bad">{k}: {(v as { error: string }).error}</p>)}
      {r && (
        <div className="space-y-3 text-sm">
          <p className="text-xs text-muted-foreground">{r.convention}</p>
          {f && !f.available && <p className="text-muted-foreground">{f.reason}</p>}
          {f?.available && (
            <>
              <p className="text-xs">
                {f.n} settlements every {fmtNum(f.interval_hours)}h since {f.first.slice(0, 10)}
                {f.gaps ? ` · ${f.gaps} gaps` : ""} · last {bp(f.last.rate)} at {f.last.ts.slice(0, 16).replace("T", " ")} UTC
              </p>
              <table className="num text-xs" data-testid="funding-windows">
                <thead className="text-muted-foreground">
                  <tr><th className="pe-3 text-start">window</th><th className="pe-3">paid by a long</th><th className="pe-3">annualized</th>
                    <th className="pe-3">positive</th><th className="pe-3">min / max</th></tr>
                </thead>
                <tbody>
                  {f.windows.map((w) => (
                    <tr key={w.days}>
                      <td className="pe-3">{w.days}d</td>
                      <td className={cn("pe-3", (w.sum ?? 0) > 0 ? "text-bad" : "text-ok")}>{pct(w.sum)}</td>
                      <td className="pe-3">{w.complete ? pct(w.annualized) : "incomplete"}</td>
                      <td className="pe-3">{pct(w.positive_share)}</td>
                      <td className="pe-3">{bp(w.min)} / {bp(w.max)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <FundingBars series={f.series} />
            </>
          )}
          {r.latest && (
            <p className="text-xs">
              Mark {fmtNum(r.latest.mark)} · index {fmtNum(r.latest.index)} ({bp(r.latest.premium_mark_vs_index)}) ·
              open interest {fmtCompact(r.latest.open_interest_contracts)} contracts
              {r.latest.open_interest_value != null && ` (≈${fmtCompact(r.latest.open_interest_value)} quote)`} at {r.latest.ts.slice(0, 16).replace("T", " ")} UTC
            </p>
          )}
          <p className="text-xs">
            {r.basis.available
              ? `Basis vs ${r.basis.spot}: last ${bp(r.basis.last?.basis)}, 90-day mean ${bp(r.basis.mean_90)} (range ${bp(r.basis.min_90)} to ${bp(r.basis.max_90)})${r.basis.stale ? " · stale" : ""}`
              : `Basis unavailable: ${r.basis.reason}`}
          </p>
          <ul className="list-disc ps-4 text-xs text-muted-foreground">
            {[...r.notes, r.open_interest_history?.note].filter(Boolean).map((n) => <li key={n}>{n}</li>)}
          </ul>
        </div>
      )}
    </Card>
  );
}
