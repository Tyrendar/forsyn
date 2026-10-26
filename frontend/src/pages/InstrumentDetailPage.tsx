import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link, useParams } from "react-router";
import { AnalystsPanel } from "@/components/AnalystsPanel";
import { DisclosuresPanel } from "@/components/DisclosuresPanel";
import { ErrorBoundary } from "@/components/ErrorBoundary";
import { OptionsPanel } from "@/components/OptionsPanel";
import { PerpetualPanel } from "@/components/PerpetualPanel";
import { StatisticsPanel } from "@/components/StatisticsPanel";
import { StrategyPanel } from "@/components/StrategyPanel";
import { type ChartLevel, type ChartMarker, type Overlay, PriceChart } from "@/components/PriceChart";
import { QuantPanel } from "@/components/QuantPanel";
import { TechnicalPanel } from "@/components/TechnicalPanel";
import { VolForecastPanel } from "@/components/VolForecastPanel";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { api, type BarSeries, type FetchReport, fmtUtc, type Timeframe } from "@/lib/api";
import { fmtJalaliDay, type PriceUnit, unitDivisor } from "@/lib/format";
import { cn } from "@/lib/utils";

function Toggle<T extends string>(props: {
  label: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (v: T) => void;
}) {
  return (
    <div role="tablist" aria-label={props.label} className="flex rounded-md border p-0.5">
      {props.options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="tab"
          aria-selected={o.value === props.value}
          onClick={() => props.onChange(o.value)}
          className={cn(
            "rounded px-2.5 py-1 text-xs",
            o.value === props.value ? "bg-muted font-medium" : "text-muted-foreground",
          )}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

function DataStatus({ s, session, jalali }: { s: BarSeries; session: boolean; jalali: boolean }) {
  const tone = {
    fresh: "text-ok",
    stale: "text-warn",
    missing: "text-muted-foreground",
    unknown: "text-muted-foreground",
  }[s.freshness];
  const missing = s.gaps.reduce((n, g) => n + g.missing, 0);
  const day = s.last_bar_open?.slice(0, 10) ?? "—";
  const lastBar =
    s.timeframe !== "1d"
      ? fmtUtc(s.last_bar_open)
      : jalali
        ? `${fmtJalaliDay(s.last_bar_open)} (${day})`
        : day;
  return (
    <div className="space-y-1 text-xs text-muted-foreground">
      <p>
        <span className={cn("font-medium", tone)}>
          {s.freshness === "stale"
            ? `Stale: ${s.bars_behind} ${session ? "trading day(s)" : "closed bar(s)"} not fetched`
            : s.freshness === "unknown"
              ? "freshness unknown"
              : s.freshness}
        </span>
        {" · "}last bar <span className="num">{lastBar}</span> · retrieved{" "}
        {fmtUtc(s.last_retrieved_at)} · source {s.sources.join(", ") || "—"}
      </p>
      {missing > 0 && (
        <p className="text-warn">
          {s.gap_basis === "calendar"
            ? `${missing} trading day(s) without a stored bar (no trades, suspension, or rejected source data) in ${s.gaps.length} gap(s).`
            : `${missing} bar(s) missing in ${s.gaps.length} gap(s).`}{" "}
          Gaps are left empty, not filled in.
        </p>
      )}
      {Boolean(s.last_fetch?.invalid_rejected) && (
        <p className="text-warn">
          Last fetch rejected {s.last_fetch?.invalid_rejected} of {s.last_fetch?.received} source
          row(s) as invalid (e.g. missing prices or close outside high/low). They are not stored or
          repaired.
        </p>
      )}
      {s.last_fetch?.error && (
        <p className="text-bad">
          Last fetch {s.last_fetch.status}: {s.last_fetch.error}
        </p>
      )}
      <p>{s.note}</p>
      {s.notes.length > 0 && (
        <ul className="list-disc ps-4">
          {s.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      )}
      {s.adjustments.length > 0 && (
        <details>
          <summary className="cursor-pointer">
            {s.adjustments.length} corporate-action adjustment(s) detected
          </summary>
          <table className="mt-1 text-xs">
            <thead>
              <tr className="text-left">
                <th className="pe-4 font-medium">First session</th>
                <th className="pe-4 font-medium">Factor</th>
                <th className="pe-4 font-medium">Matches source record</th>
                <th className="font-medium">Used</th>
              </tr>
            </thead>
            <tbody>
              {[...s.adjustments].reverse().map((a) => (
                <tr key={a.date}>
                  <td className="num pe-4">
                    {fmtJalaliDay(a.date)} ({a.date.slice(0, 10)})
                  </td>
                  <td className="num pe-4">{a.factor.toFixed(4)}</td>
                  <td className={cn("pe-4", a.status !== "explained" && "text-warn")}>
                    {a.status === "explained"
                      ? a.explained_by.join(", ")
                      : a.status === "data_gap"
                        ? `none; ${a.missing_sessions} session(s) missing in between (likely a data gap)`
                        : "none (consecutive sessions re-based)"}
                  </td>
                  <td>{a.applied ? "yes" : "no"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </div>
  );
}

function reportText(r: FetchReport): string {
  if (r.status === "error") return `Fetch failed (${r.error_kind}): ${r.error}`;
  const parts = [`Fetched from ${r.source}: ${r.stored} closed bar(s) stored`];
  if (r.incomplete_dropped) parts.push(`${r.incomplete_dropped} forming candle skipped`);
  if (r.no_trade) parts.push(`${r.no_trade} no-trade session(s) skipped`);
  if (r.invalid.length) parts.push(`${r.invalid.length} invalid rejected`);
  if (r.corporate_actions) parts.push(`${r.corporate_actions} corporate-action record(s)`);
  return parts.join(", ") + (r.status === "partial" ? ` (partial: ${r.error})` : "");
}

export function InstrumentDetailPage() {
  const id = Number(useParams().id);
  const [tfChoice, setTf] = useState<Timeframe | null>(null);
  const [adjusted, setAdjusted] = useState(true);
  const [unit, setUnit] = useState<PriceUnit>("IRR");
  const qc = useQueryClient();

  const inst = useQuery({ queryKey: ["instrument", id], queryFn: () => api.instrument(id) });
  const caps = useQuery({ queryKey: ["caps", id], queryFn: () => api.capabilities(id) });
  const timeframes = caps.data?.timeframes ?? [];
  const tf: Timeframe = tfChoice ?? (timeframes.includes("1d") ? "1d" : (timeframes[0] ?? "1d"));
  const adjust = Boolean(caps.data?.adjustable && adjusted);
  const session = Boolean(caps.data?.calendar);
  const isRial = caps.data?.price_unit === "IRR";

  const series = useQuery({
    queryKey: ["bars", id, tf, adjust],
    queryFn: () => api.bars(id, tf, adjust),
    enabled: caps.isSuccess,
  });
  const refresh = useMutation({
    mutationFn: (full: boolean) => api.refreshBars(id, tf, full),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["bars", id, tf] });
      qc.invalidateQueries({ queryKey: ["technical", id] });
      qc.invalidateQueries({ queryKey: ["mtf", id] });
    },
  });
  const hasBars = Boolean(series.data?.bars.length);
  // Same window as the chart (bars endpoint default: 1000) so overlays line up.
  const technical = useQuery({
    queryKey: ["technical", id, tf, adjust],
    queryFn: () => api.technical(id, tf, adjust, 1000),
    enabled: hasBars,
  });
  const mtf = useQuery({ queryKey: ["mtf", id], queryFn: () => api.mtf(id), enabled: hasBars });
  const quant = useQuery({
    queryKey: ["quant", id, tf],
    queryFn: () => api.quant(id, tf),
    enabled: hasBars,
  });
  const [show, setShow] = useState({ ma: true, bb: false, levels: true, breakouts: true, rsi: true });

  const div = isRial ? unitDivisor(unit) : 1;
  const bars = useMemo(
    () =>
      (series.data?.bars ?? []).map((b) =>
        div === 1 ? b : { ...b, o: b.o / div, h: b.h / div, l: b.l / div, c: b.c / div },
      ),
    [series.data, div],
  );

  const t = technical.data;
  const chartExtras = useMemo(() => {
    const o = t?.overlays ?? {};
    const overlays: Overlay[] = [];
    if (show.ma) {
      overlays.push(
        { key: "sma20", color: "#f59e0b", points: o.sma20 ?? [] },
        { key: "sma50", color: "#3b82f6", points: o.sma50 ?? [] },
        { key: "sma200", color: "#a855f7", points: o.sma200 ?? [] },
      );
    }
    if (show.bb) {
      for (const k of ["bb_upper", "bb_lower"])
        overlays.push({ key: k, color: "#94a3b8", points: o[k] ?? [], dashed: true });
    }
    const levels: ChartLevel[] = show.levels
      ? (t?.levels ?? []).map((l) => ({ price: l.price, kind: l.kind, label: `${l.kind[0].toUpperCase()}${l.touches}` }))
      : [];
    const markers: ChartMarker[] = show.breakouts
      ? (t?.breakouts ?? []).map((b) => ({
          t: Math.floor(new Date(b.ts).getTime() / 1000),
          direction: b.direction,
          text: b.status === "failed" ? "failed" : "breakout",
        }))
      : [];
    return { overlays, levels, markers, rsi: show.rsi ? o.rsi14 : undefined };
  }, [t, show]);

  if (inst.error) return <p className="text-sm text-bad">{inst.error.message}</p>;
  const i = inst.data;
  const persian = Boolean(i?.name_fa);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div dir={persian ? "rtl" : undefined} lang={persian ? "fa" : undefined}>
          <h1 className="text-lg font-semibold">{i ? <bdi>{i.symbol}</bdi> : "Loading…"}</h1>
          {i && (
            <p className="text-sm text-muted-foreground">
              {persian ? <bdi>{i.name_fa}</bdi> : i.name} · {i.venue.name}
              {i.exchange && ` (${i.exchange})`} · {i.instrument_type}
              {i.isin && (
                <>
                  {" · "}
                  <span className="num">{i.isin}</span>
                </>
              )}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {timeframes.length > 1 && (
            <Toggle
              label="Timeframe"
              value={tf}
              options={timeframes.map((t) => ({ value: t, label: t }))}
              onChange={setTf}
            />
          )}
          {caps.data?.adjustable && (
            <Toggle
              label="Price adjustment"
              value={adjusted ? "adj" : "raw"}
              options={[
                { value: "adj", label: "Adjusted" },
                { value: "raw", label: "Unadjusted" },
              ]}
              onChange={(v) => setAdjusted(v === "adj")}
            />
          )}
          {isRial && (
            <Toggle
              label="Price unit"
              value={unit}
              options={[
                { value: "IRR", label: "Rial" },
                { value: "toman", label: "Toman" },
              ]}
              onChange={setUnit}
            />
          )}
          <Button
            onClick={() => refresh.mutate(false)}
            disabled={refresh.isPending || !caps.isSuccess}
          >
            {refresh.isPending ? "Fetching…" : "Fetch latest"}
          </Button>
          {session && (
            <Button
              variant="outline"
              title="Re-download the whole history and fill holes (never deletes stored bars)"
              onClick={() => refresh.mutate(true)}
              disabled={refresh.isPending}
            >
              Re-fetch all
            </Button>
          )}
        </div>
      </div>

      {(refresh.data || refresh.error) && (
        <p
          role="status"
          className={cn(
            "text-xs",
            refresh.error || refresh.data?.status === "error" ? "text-bad" : "text-muted-foreground",
          )}
        >
          {refresh.error ? `Fetch failed: ${refresh.error.message}` : reportText(refresh.data!)}
        </p>
      )}

      <Card>
        {series.error || caps.error ? (
          <p className="text-sm text-bad">
            Could not load bars: {(series.error ?? caps.error)?.message}
          </p>
        ) : !series.data ? (
          <p className="text-sm text-muted-foreground">Loading…</p>
        ) : bars.length === 0 ? (
          <p className="py-16 text-center text-sm text-muted-foreground">
            No {tf} bars stored yet. Use “Fetch latest” to download closed bars from the venue.
          </p>
        ) : (
          <div className="space-y-3">
            {isRial && (
              <p className="text-xs text-muted-foreground">
                Prices in {unit === "IRR" ? "rials (IRR, as published)" : "tomans (IRR ÷ 10)"}
                {adjust ? ", adjusted for corporate actions" : ", unadjusted"}.
              </p>
            )}
            <ErrorBoundary key={`${tf}-${adjust}-${unit}`} label="Chart">
              <PriceChart bars={bars} scale={div} {...chartExtras} />
            </ErrorBoundary>
            <DataStatus s={series.data} session={session} jalali={persian} />
          </div>
        )}
      </Card>

      {hasBars && (
        <div className="flex flex-wrap gap-3 text-xs text-muted-foreground" aria-label="Chart overlays">
          {(
            [
              ["ma", "SMA 20/50/200"],
              ["bb", "Bollinger 20,2"],
              ["levels", "Support/resistance"],
              ["breakouts", "Breakouts"],
              ["rsi", "RSI(14) pane"],
            ] as const
          ).map(([k, label]) => (
            <label key={k} className="flex items-center gap-1">
              <input
                type="checkbox"
                checked={show[k]}
                onChange={(e) => setShow({ ...show, [k]: e.target.checked })}
              />
              {label}
            </label>
          ))}
        </div>
      )}

      {technical.error && (
        <p className="text-sm text-bad">Technical analysis failed: {technical.error.message}</p>
      )}
      {t && (
        <ErrorBoundary key={`ta-${tf}-${adjust}`} label="Technical analysis">
          <TechnicalPanel t={t} mtf={mtf.data} scale={div} />
        </ErrorBoundary>
      )}

      {hasBars && (
        <ErrorBoundary label="AI analysts">
          <AnalystsPanel id={id} />
        </ErrorBoundary>
      )}
      {quant.data && (
        <ErrorBoundary key={`q-${tf}`} label="Risk statistics">
          <QuantPanel q={quant.data} />
        </ErrorBoundary>
      )}
      {hasBars && (
        <ErrorBoundary label="Statistics">
          <StatisticsPanel id={id} />
        </ErrorBoundary>
      )}
      {hasBars && (
        <ErrorBoundary label="Volatility models">
          <VolForecastPanel id={id} />
        </ErrorBoundary>
      )}
      {i && i.venue.code === "kucoin-futures" && i.instrument_type === "perpetual" && (
        <ErrorBoundary label="Perpetual">
          <PerpetualPanel id={id} />
        </ErrorBoundary>
      )}
      {i && ["TSE", "IFB"].includes(i.venue.code) && i.instrument_type !== "option" && (
        <ErrorBoundary label="Options">
          <OptionsPanel id={id} />
        </ErrorBoundary>
      )}
      {i && ["TSE", "IFB"].includes(i.venue.code) && i.instrument_type !== "option" && (
        <ErrorBoundary label="Strategies">
          <StrategyPanel id={id} />
        </ErrorBoundary>
      )}
      {hasBars && (
        <Link to={`/instruments/${id}/backtest`} className="inline-block text-sm text-primary underline">
          Backtest a strategy on this instrument →
        </Link>
      )}

      {caps.data?.disclosures && <DisclosuresPanel id={id} />}
    </div>
  );
}
