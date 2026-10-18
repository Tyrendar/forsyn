import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { type PaperPosition, api } from "@/lib/api";
import { cn } from "@/lib/utils";

const fmt = (x: number | null | undefined, d = 6) =>
  x == null ? "–" : Number(x.toPrecision(d)).toLocaleString();
const STATUS_TONE: Record<string, string> = {
  pending: "text-warn",
  open: "text-primary",
  closed: "text-muted-foreground",
  cancelled: "text-muted-foreground",
};

function PositionRow({ p, onClose, busy }: { p: PaperPosition; onClose: () => void; busy: boolean }) {
  const active = p.status === "pending" || p.status === "open";
  return (
    <tr className="border-t align-top">
      <td className="py-1.5 pe-2">
        <Link to={`/instruments/${p.instrument_id}`} className="font-medium hover:underline">
          {p.symbol}
        </Link>
        {p.name_fa && <div className="text-xs text-muted-foreground" dir="rtl">{p.name_fa}</div>}
      </td>
      <td className="pe-2">{p.direction}</td>
      <td className={cn("pe-2", STATUS_TONE[p.status])}>
        {p.status}
        {p.exit_reason && <span className="text-xs"> ({p.exit_reason})</span>}
      </td>
      <td className="num pe-2">{fmt(p.quantity, 8)}</td>
      <td className="num pe-2 text-xs">
        zone {fmt(p.entry_zone[0])}–{fmt(p.entry_zone[1])}
        <br />
        stop {fmt(p.stop)} · target {fmt(p.target)}
      </td>
      <td className="num pe-2">{fmt(p.fill_price)}</td>
      <td className="num pe-2">{fmt(p.exit_price ?? (p.status === "open" ? p.last_close : null))}</td>
      <td className={cn("num pe-2", (p.net_pnl ?? 0) >= 0 ? "text-ok" : "text-bad")}>
        {fmt(p.net_pnl, 5)} {p.net_pnl != null && p.currency}
        {p.unrealized && p.net_pnl != null && <div className="text-xs text-muted-foreground">unrealized</div>}
      </td>
      <td className="num pe-2">{p.r_multiple == null ? "–" : `${p.r_multiple.toFixed(2)}R`}</td>
      <td>
        {active && (
          <Button variant="outline" onClick={onClose} disabled={busy}>
            {p.status === "pending" ? "Cancel" : "Close"}
          </Button>
        )}
        <details className="text-xs">
          <summary className="cursor-pointer text-muted-foreground">events ({p.events.length})</summary>
          <ul>
            {p.events.map((e) => (
              <li key={e.ts + e.kind}>
                {e.ts.slice(0, 10)} {e.message}
              </li>
            ))}
          </ul>
        </details>
      </td>
    </tr>
  );
}

/** Simulated positions from approved plans. Nothing is sent to a broker. */
export function PaperPage() {
  const qc = useQueryClient();
  const positions = useQuery({ queryKey: ["paperPositions"], queryFn: () => api.paperPositions() });
  const perf = useQuery({ queryKey: ["paperPerformance"], queryFn: api.paperPerformance });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["paperPositions"] });
    qc.invalidateQueries({ queryKey: ["paperPerformance"] });
    qc.invalidateQueries({ queryKey: ["monitorStatus"] });
  };
  const monitor = useMutation({ mutationFn: () => api.runMonitor(true), onSuccess: refresh });
  const close = useMutation({ mutationFn: (id: number) => api.closePaper(id), onSuccess: refresh });
  const rows = positions.data ?? [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-xl font-semibold">Paper trading</h1>
        <Button onClick={() => monitor.mutate()} disabled={monitor.isPending}>
          {monitor.isPending ? "Updating…" : "Update now"}
        </Button>
      </div>
      <p className="text-sm text-muted-foreground">
        Simulated positions opened from plans the risk gate approved. They are filled on new daily bars
        conservatively: limit fills in the entry zone, gaps at the open, the stop assumed before the target
        in the same bar, no fills on sessions locked at one price. P&amp;L is net of the venue cost
        assumptions. Nothing is sent to a broker; live trading is not implemented.
      </p>
      {monitor.data && (
        <p className="text-xs text-muted-foreground">
          Updated {monitor.data.positions} active position(s): {monitor.data.events} new event(s)
          {monitor.data.refresh_errors.length > 0 && `; refresh failed for ${monitor.data.refresh_errors.join(", ")}`}.
        </p>
      )}
      {monitor.error && <p className="text-sm text-bad">{monitor.error.message}</p>}
      {close.error && <p className="text-sm text-bad">{close.error.message}</p>}
      <div className="grid gap-3 md:grid-cols-2">
        {(perf.data ?? []).map((p) => (
          <Card key={p.currency} className="space-y-1 text-sm">
            <CardTitle className="mb-1">{p.currency}</CardTitle>
            <div className="num">
              Realized net {fmt(p.realized_net, 5)} · {p.closed_trades} closed trade(s)
              {p.win_rate != null && ` · win rate ${(p.win_rate * 100).toFixed(0)}%`}
              {p.avg_r != null && ` · avg ${p.avg_r.toFixed(2)}R`}
            </div>
            <div className="num">
              Open {p.open_positions} · unrealized {fmt(p.unrealized_net, 5)} · exposure {fmt(p.exposure, 5)}
            </div>
            <p className="text-xs text-muted-foreground">{p.note}</p>
          </Card>
        ))}
      </div>
      <Card>
        <CardTitle>Positions</CardTitle>
        {rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No paper positions yet. Open one from an approved trade plan on an instrument page.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-muted-foreground">
                <tr>
                  <th>Instrument</th>
                  <th>Side</th>
                  <th>Status</th>
                  <th>Qty</th>
                  <th>Plan</th>
                  <th>Fill</th>
                  <th>Exit / mark</th>
                  <th>Net P&amp;L</th>
                  <th>R</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {rows.map((p) => (
                  <PositionRow key={p.id} p={p} onClose={() => close.mutate(p.id)} busy={close.isPending} />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
