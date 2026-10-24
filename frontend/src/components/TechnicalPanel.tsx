import { Card, CardTitle } from "@/components/ui/card";
import type { DataQuality, Mtf, StateOut, Technical } from "@/lib/api";
import { fmtNum } from "@/lib/format";
import { cn } from "@/lib/utils";

function tone(label: string | undefined) {
  if (!label) return "text-muted-foreground";
  if (label.startsWith("uptrend") || label.startsWith("positive")) return "text-ok";
  if (label.startsWith("downtrend") || label.startsWith("negative")) return "text-bad";
  return "text-warn";
}

function StateBox({ title, s }: { title: string; s: StateOut | null }) {
  return (
    <div>
      <div className="text-xs text-muted-foreground">{title}</div>
      <div className={cn("font-medium", tone(s?.label))}>
        {s ? s.label : "—"}
        {s?.strength && <span className="text-muted-foreground"> · {s.strength}</span>}
      </div>
      {s && s.evidence.length > 0 && (
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer">evidence</summary>
          <ul className="list-disc ps-4">
            {s.evidence.map((e) => (
              <li key={e} className="num">
                {e}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

const QUALITY_TONE: Record<DataQuality["state"], string> = {
  valid: "text-ok",
  degraded: "text-warn",
  insufficient: "text-warn",
  invalid: "text-bad",
};

function QualityLine({ q }: { q: DataQuality }) {
  const flagged = q.issues.filter((i) => i.severity !== "info");
  const info = q.issues.filter((i) => i.severity === "info");
  return (
    <div className="text-xs">
      <span className="text-muted-foreground">Data quality: </span>
      <span className={cn("font-medium", QUALITY_TONE[q.state])}>{q.state}</span>
      {flagged.length > 0 && <span className="text-warn"> · {flagged.map((i) => i.message).join("; ")}</span>}
      {info.length > 0 && (
        <details className="text-muted-foreground">
          <summary className="cursor-pointer">notes ({info.length})</summary>
          <ul className="list-disc ps-4">
            {info.map((i) => (
              <li key={i.code}>
                {i.message}
                {i.count > 0 && ` (${i.count})`}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

/** Deterministic technical summary: conclusions first, numbers and evidence on demand. */
export function TechnicalPanel({ t, mtf, scale }: { t: Technical; mtf?: Mtf; scale: number }) {
  const px = (v: number | null | undefined) => fmtNum(v == null ? v : v / scale);
  const rs = t.relative_strength;
  return (
    <Card className="space-y-4">
      <div className="flex items-baseline justify-between gap-2">
        <CardTitle className="mb-0">Technical analysis ({t.timeframe})</CardTitle>
        <span className="text-xs text-muted-foreground">
          {t.bars_used} bars · as of {t.as_of?.slice(0, 16).replace("T", " ") ?? "—"} UTC
          {t.adjusted ? " · adjusted" : ""} · calculated, not predicted
        </span>
      </div>

      {t.data_quality && <QualityLine q={t.data_quality} />}

      {t.warnings.length > 0 && (
        <ul className="space-y-1 text-xs text-warn">
          {t.warnings.map((w) => (
            <li key={w}>⚠ {w}</li>
          ))}
        </ul>
      )}

      {t.bars_used > 0 && (
        <>
          <div className="grid gap-4 sm:grid-cols-3">
            <StateBox title="Trend" s={t.trend} />
            <StateBox title="Momentum" s={t.momentum} />
            <div>
              <div className="text-xs text-muted-foreground">Timeframes</div>
              <div className={cn("font-medium", tone(mtf?.agreement.replace("aligned: ", "")))}>
                {mtf?.agreement ?? "—"}
              </div>
              {mtf && (
                <ul className="text-xs text-muted-foreground">
                  {mtf.timeframes.map((r) => (
                    <li key={r.timeframe}>
                      {r.timeframe}: {r.trend?.label ?? "no data"} ({r.bars} bars
                      {r.derived_from ? `, from completed ${r.derived_from} bars` : `, ${r.freshness}`})
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          <div className="grid gap-4 text-sm sm:grid-cols-3">
            <div>
              <div className="text-xs text-muted-foreground">Volatility</div>
              <div className="num">
                ATR(14) {px(t.volatility?.atr14)} ({fmtNum(t.volatility?.atr_pct)}%)
              </div>
              <div className="num text-xs text-muted-foreground">
                realized vol(20) {fmtNum((t.volatility?.realized_vol_20 ?? NaN) * 100)}%
                {t.volatility?.annualized
                  ? ` annualized (${t.volatility.periods_per_year} periods/yr)`
                  : " per bar"}
              </div>
            </div>
            <div>
              <div className="text-xs text-muted-foreground">Relative strength</div>
              {rs?.benchmark ? (
                <div className="num">
                  vs {rs.benchmark}:{" "}
                  {Object.entries(rs.excess_return_pct)
                    .map(([w, v]) => `${w}b ${v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(1)}pp`}`)
                    .join(" · ")}
                </div>
              ) : (
                <div className="text-xs text-muted-foreground">{rs?.reason ?? "—"}</div>
              )}
            </div>
            <div>
              <div className="text-xs text-muted-foreground">Volume / liquidity</div>
              {t.volume?.available ? (
                <div className="num">rel. volume(20) {fmtNum(t.volume.relative_volume_20)}×</div>
              ) : (
                <div className="text-xs text-muted-foreground">{t.volume?.reason}</div>
              )}
              {t.liquidity && (
                <div className="num text-xs text-muted-foreground">
                  avg traded value(20) {fmtNum(t.liquidity.avg_traded_value_20)}{" "}
                  {t.liquidity.currency}
                </div>
              )}
            </div>
          </div>

          <div className="grid gap-4 text-sm sm:grid-cols-2">
            <div>
              <div className="text-xs text-muted-foreground">Nearest support / resistance</div>
              {t.levels.length === 0 ? (
                <div className="text-xs text-muted-foreground">no confirmed pivot clusters</div>
              ) : (
                <ul className="num text-xs">
                  {t.levels.map((l) => (
                    <li key={`${l.kind}${l.price}`} className={l.kind === "support" ? "text-ok" : "text-bad"}>
                      {l.kind} {px(l.price)} ({l.distance_pct > 0 ? "+" : ""}
                      {l.distance_pct.toFixed(1)}%, {l.touches} touch{l.touches > 1 ? "es" : ""})
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div>
              <div className="text-xs text-muted-foreground">Recent breakouts (20-bar range)</div>
              {t.breakouts.length === 0 ? (
                <div className="text-xs text-muted-foreground">none</div>
              ) : (
                <ul className="num text-xs">
                  {[...t.breakouts].reverse().map((b) => (
                    <li key={b.ts}>
                      {b.ts.slice(0, 10)} {b.direction} through {px(b.level)}:{" "}
                      <span className={b.status === "failed" ? "text-warn" : ""}>{b.status}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          <details className="text-xs">
            <summary className="cursor-pointer text-muted-foreground">
              All indicator values ({t.indicators.length})
            </summary>
            <table className="num mt-1">
              <tbody>
                {t.indicators.map((i) => (
                  <tr key={`${i.name}${i.params}`}>
                    <td className="pe-4">{i.name}</td>
                    <td className="pe-4 text-muted-foreground">{i.params}</td>
                    <td>
                      {i.value == null ? "n/a (insufficient history)" : fmtNum(i.value)}
                      {i.unit}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="mt-1 text-muted-foreground">
              Moving averages, ATR and levels are in the instrument's quote currency
              {scale !== 1 ? " (raw values above are in rials)" : ""}.
            </p>
          </details>
        </>
      )}
    </Card>
  );
}
