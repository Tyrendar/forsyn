import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router";
import { ErrorBoundary } from "@/components/ErrorBoundary";
import { PriceChart } from "@/components/PriceChart";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { api, type BarSeries, fmtUtc, type Timeframe } from "@/lib/api";
import { cn } from "@/lib/utils";

const TIMEFRAMES: Timeframe[] = ["1h", "4h", "1d"];

function DataStatus({ s }: { s: BarSeries }) {
  const tone = { fresh: "text-ok", stale: "text-warn", missing: "text-muted-foreground" }[
    s.freshness
  ];
  const missingBars = s.gaps.reduce((n, g) => n + g.missing, 0);
  return (
    <div className="space-y-1 text-xs text-muted-foreground">
      <p>
        <span className={cn("font-medium", tone)}>
          {s.freshness === "stale" ? `Stale: ${s.bars_behind} closed bar(s) not fetched` : s.freshness}
        </span>
        {" · "}last closed bar {fmtUtc(s.last_bar_open)} · retrieved {fmtUtc(s.last_retrieved_at)}
        {" · "}source {s.sources.join(", ") || "—"}
      </p>
      {missingBars > 0 && (
        <p className="text-warn">
          {missingBars} bar(s) missing in {s.gaps.length} gap(s) in the shown range. Gaps are
          left empty, not filled in.
        </p>
      )}
      {s.last_fetch?.error && (
        <p className="text-bad">
          Last fetch {s.last_fetch.status}: {s.last_fetch.error}
        </p>
      )}
      <p>{s.note}</p>
    </div>
  );
}

export function InstrumentDetailPage() {
  const id = Number(useParams().id);
  const [tf, setTf] = useState<Timeframe>("1d");
  const qc = useQueryClient();

  const inst = useQuery({ queryKey: ["instrument", id], queryFn: () => api.instrument(id) });
  const series = useQuery({ queryKey: ["bars", id, tf], queryFn: () => api.bars(id, tf) });
  const refresh = useMutation({
    mutationFn: () => api.refreshBars(id, tf),
    onSettled: () => qc.invalidateQueries({ queryKey: ["bars", id, tf] }),
  });
  const report = refresh.data;

  if (inst.error) return <p className="text-sm text-bad">{inst.error.message}</p>;
  const i = inst.data;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h1 className="text-lg font-semibold">
          {i ? (
            <>
              <bdi>{i.symbol}</bdi>{" "}
              <span className="text-sm font-normal text-muted-foreground">
                {i.venue.name} · {i.instrument_type} · quoted in {i.quote_currency}
              </span>
            </>
          ) : (
            "Loading…"
          )}
        </h1>
        <div className="flex items-center gap-2">
          <div role="tablist" aria-label="Timeframe" className="flex rounded-md border p-0.5">
            {TIMEFRAMES.map((t) => (
              <button
                key={t}
                type="button"
                role="tab"
                aria-selected={t === tf}
                onClick={() => setTf(t)}
                className={cn(
                  "rounded px-2.5 py-1 text-xs",
                  t === tf ? "bg-muted font-medium" : "text-muted-foreground",
                )}
              >
                {t}
              </button>
            ))}
          </div>
          <Button onClick={() => refresh.mutate()} disabled={refresh.isPending}>
            {refresh.isPending ? "Fetching…" : "Fetch latest"}
          </Button>
        </div>
      </div>

      {(report || refresh.error) && (
        <p
          role="status"
          className={cn(
            "text-xs",
            refresh.error || report?.status === "error" ? "text-bad" : "text-muted-foreground",
          )}
        >
          {refresh.error
            ? `Fetch failed: ${refresh.error.message}`
            : report?.status === "error"
              ? `Fetch failed (${report.error_kind}): ${report.error}`
              : `Fetched from ${report?.source}: ${report?.stored} closed bar(s) stored` +
                (report?.incomplete_dropped ? `, ${report.incomplete_dropped} forming candle skipped` : "") +
                (report?.invalid.length ? `, ${report.invalid.length} invalid rejected` : "") +
                (report?.status === "partial" ? ` (partial: ${report.error})` : "")}
        </p>
      )}

      <Card>
        {series.error ? (
          <p className="text-sm text-bad">Could not load bars: {series.error.message}</p>
        ) : !series.data ? (
          <p className="text-sm text-muted-foreground">Loading…</p>
        ) : series.data.bars.length === 0 ? (
          <p className="py-16 text-center text-sm text-muted-foreground">
            No {tf} bars stored yet. Use “Fetch latest” to download closed bars from the venue.
          </p>
        ) : (
          <div className="space-y-3">
            <ErrorBoundary key={tf} label="Chart">
              <PriceChart bars={series.data.bars} />
            </ErrorBoundary>
            <DataStatus s={series.data} />
          </div>
        )}
      </Card>
    </div>
  );
}
