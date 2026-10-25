import { Card, CardTitle } from "@/components/ui/card";
import type {
  DataQuality,
  ModuleOut,
  Mtf,
  RegimeOut,
  SetupDetails,
  StateOut,
  StructureOut,
  Technical,
  TradabilityOut,
  ProfileOut,
  VwapOut,
  Zone,
} from "@/lib/api";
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

function regimeTone(trend: string) {
  if (trend.endsWith(" up")) return "text-ok";
  if (trend.endsWith(" down")) return "text-bad";
  return "text-warn";
}

function RegimeBox({ g }: { g: RegimeOut }) {
  return (
    <div>
      <div className="text-xs text-muted-foreground">Regime (rule labels, not probabilities)</div>
      <div className={cn("font-medium", regimeTone(g.trend))}>
        {g.trend} · volatility {g.volatility}
      </div>
      <div className="text-xs text-muted-foreground">
        returns: {g.serial_dependence}
        {g.noise ? " · noisy" : ""} · {g.liquidity}
        {g.transition &&
          ` · changed from ${g.transition.from} on ${g.transition.last_change.slice(0, 10)}`}
      </div>
    </div>
  );
}

function StructureBox({ s, px }: { s: StructureOut; px: (v: number) => string }) {
  const brk = s.breaks.at(-1);
  return (
    <div>
      <div className="text-xs text-muted-foreground">
        Structure (confirmed swings, k={s.pivot_k})
      </div>
      <div className="font-medium">{s.state}</div>
      <div className="num text-xs text-muted-foreground">
        {brk
          ? `last ${brk.event} ${brk.direction} through ${px(brk.level)} (${brk.ts.slice(0, 10)})`
          : "no structure break yet"}
        {s.provisional.map((w) => ` · provisional ${w.kind} ${px(w.price)} (unconfirmed)`).join("")}
      </div>
    </div>
  );
}

const SIDE_TONE = { support: "text-ok", resistance: "text-bad", inside: "text-warn" } as const;

function ZoneList({ zones, px }: { zones: Zone[]; px: (v: number) => string }) {
  return (
    <ul className="num space-y-0.5 text-xs">
      {[...zones].reverse().map((z) => (
        <li key={`${z.low}-${z.high}`} className={SIDE_TONE[z.side]}>
          {z.side} {px(z.low)}–{px(z.high)} ({z.distance_atr > 0 ? "+" : ""}
          {z.distance_atr.toFixed(1)} ATR) · {z.independent_families}{" "}
          {z.independent_families === 1 ? "family" : "families"} · {z.touches} touches · retests{" "}
          {z.retests_held}/{z.retests_held + z.retests_failed} held
          <span className="text-muted-foreground"> · {z.sources.slice(0, 3).join(", ")}</span>
        </li>
      ))}
    </ul>
  );
}

function VwapBox({ v, px }: { v: VwapOut; px: (x: number) => string }) {
  return (
    <div>
      <div className="text-xs text-muted-foreground">
        VWAP {v.price_basis ? `(${v.price_basis})` : ""}
      </div>
      {v.availability !== "available" ? (
        <div className="text-xs text-muted-foreground">unavailable: {v.reason}</div>
      ) : (
        <ul className="num text-xs">
          {(v.lines ?? [])
            .filter((l) => l.available)
            .map((l) => (
              <li key={l.anchor} className={l.position === "above" ? "text-ok" : "text-bad"}>
                {l.anchor}: {px(l.vwap ?? NaN)} ({l.position})
                {l.events?.length ? ` · ${l.events.at(-1)?.event}` : ""}
              </li>
            ))}
        </ul>
      )}
    </div>
  );
}

function ProfileBox({ p, px }: { p: ProfileOut; px: (x: number) => string }) {
  return (
    <div>
      <div className="text-xs text-muted-foreground">Volume profile (estimated from bars)</div>
      {p.availability !== "available" ? (
        <div className="text-xs text-muted-foreground">unavailable: {p.reason}</div>
      ) : (
        <>
          <ul className="num text-xs">
            {(p.profiles ?? [])
              .filter((x) => !x.developing)
              .map((x) => (
                <li key={x.profile}>
                  {x.profile}: POC {px(x.poc)} · VA {px(x.val)}–{px(x.vah)}
                </li>
              ))}
          </ul>
          {p.acceptance_vs_prior && (
            <div className="text-xs text-muted-foreground">{p.acceptance_vs_prior}</div>
          )}
        </>
      )}
    </div>
  );
}

function TradabilityBox({ r }: { r: TradabilityOut }) {
  const label =
    r.tradable === true ? "no blocking condition" : r.tradable === false ? "not tradable now" : "not assessable";
  return (
    <div>
      <div className="text-xs text-muted-foreground">Tradability</div>
      <div className={cn("font-medium", r.tradable === false ? "text-bad" : r.tradable ? "text-ok" : "text-warn")}>
        {label}
      </div>
      <div className="num text-xs text-muted-foreground">
        {r.blocking_reasons.length > 0 && `${r.blocking_reasons.join("; ")} · `}
        {r.capacity_per_bar != null &&
          `capacity ${fmtNum(r.capacity_per_bar)} ${r.currency}/bar at ${Math.round((r.participation ?? 0) * 100)}%`}
        {r.gaps.share_ge_threshold != null &&
          ` · gaps ≥${r.gaps.threshold_atr} ATR on ${Math.round(r.gaps.share_ge_threshold * 100)}% of bars`}
        {" · spread/depth unavailable"}
      </div>
    </div>
  );
}

const PATTERN_MODULES: Record<string, string> = {
  chart_patterns: "Chart patterns (from confirmed swings; alternatives kept)",
  candles: "Candlestick patterns (recent bars)",
  divergence: "Divergence (confirmed pivot pairs)",
  gaps: "Gaps (type is a hypothesis)",
  elliott: "Elliott Wave candidates (not validated; no definitive count)",
};
const STATUS_TONE: Record<string, string> = {
  confirmed: "text-ok",
  failed: "text-muted-foreground line-through",
  provisional: "text-warn",
};

function PatternModules({ modules }: { modules: ModuleOut[] }) {
  const shown = modules.filter((m) => m.module in PATTERN_MODULES);
  if (!shown.length) return null;
  return (
    <div className="grid gap-4 text-sm sm:grid-cols-2">
      {shown.map((m) => (
        <div key={m.module}>
          <div className="text-xs text-muted-foreground">{PATTERN_MODULES[m.module]}</div>
          {m.findings.length === 0 ? (
            <div className="text-xs text-muted-foreground">none detected</div>
          ) : (
            <ul className="num text-xs">
              {[...m.findings]
                .sort((a, b) => (b.detected_at ?? "").localeCompare(a.detected_at ?? ""))
                .slice(0, 6)
                .map((f) => (
                <li key={`${f.name}${f.detected_at}`} title={f.invalidation ?? undefined}>
                  <span className={m.module === "elliott" ? "" /* direction = implied next move; name says the wave */
                    : f.direction === "bullish" ? "text-ok" : f.direction === "bearish" ? "text-bad" : ""}>
                    {f.name}
                  </span>{" "}
                  <span className={STATUS_TONE[f.status] ?? "text-muted-foreground"}>{f.status}</span>{" "}
                  <span className="text-muted-foreground">
                    {(f.confirmed_at ?? f.detected_at ?? "").slice(0, 10)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      ))}
    </div>
  );
}

function FibBox({ fib, px }: { fib: NonNullable<Technical["fibonacci"]>; px: (x: number) => string }) {
  return (
    <div className="text-sm">
      <div className="text-xs text-muted-foreground">
        Fibonacci (confirmed-swing anchors; only levels with zone confluence are listed)
      </div>
      <ul className="num text-xs">
        {fib.legs.map((leg) => {
          const conf = leg.levels.filter((l) => l.confluence.length > 0);
          return (
            <li key={leg.leg}>
              {leg.leg} {px(leg.from.price)} → {px(leg.to.price)}:{" "}
              {conf.length === 0
                ? "no confluent level"
                : conf.map((l) => `${l.kind[0]}${l.ratio} ${px(l.price)} (${l.confluence[0]})`).join(" · ")}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function AdvancedBox({ t }: { t: Technical }) {
  const c = t.cycles;
  const rel = t.relative;
  const effects = c
    ? Object.entries(c.seasonality).flatMap(([k, v]) => v.effects.map((e) => `${k} ${e.group}`))
    : [];
  return (
    <div className="grid gap-4 text-sm sm:grid-cols-3">
      <div>
        <div className="text-xs text-muted-foreground">Elliott Wave</div>
        <div className="text-xs">
          {t.elliott?.availability === "available" ? t.elliott.summary : `${t.elliott?.availability}: ${t.elliott?.reason}`}
        </div>
      </div>
      {c && (
        <div>
          <div className="text-xs text-muted-foreground">Cycles and seasonality (past only)</div>
          <div className="num text-xs">
            autocorrelation lags: {c.autocorrelation.significant_lags?.join(", ") || "none significant"}
            {" · "}
            {c.cycle.dominant
              ? `period ${fmtNum(c.cycle.dominant.period)} bars (${c.cycle.stable ? "stable" : "not stable out of sample"})`
              : "no dominant period"}
            {" · "}seasonal effects: {effects.length ? effects.join(", ") : "none surviving"}
          </div>
        </div>
      )}
      {rel && (
        <div>
          <div className="text-xs text-muted-foreground">Relative strength</div>
          <div className="num text-xs">
            {rel.availability === "available"
              ? `${rel.leadership} vs ${rel.benchmark} · beta ${fmtNum(rel.beta)} · downside beta ${fmtNum(rel.downside_beta)} · ${rel.cross_asset}`
              : `${rel.availability}: ${rel.reason}`}
          </div>
          <div className="text-xs text-muted-foreground">market breadth: unavailable</div>
        </div>
      )}
    </div>
  );
}

const VOTE_TONE: Record<string, string> = { bullish: "text-ok", bearish: "text-bad" };
const pct = (x: number | null | undefined) => (x == null ? "–" : `${(x * 100).toFixed(2)}%`);

function SetupsBox({ t, px }: { t: Technical; px: (x: number) => string }) {
  const setups = t.modules?.find((m) => m.module === "setups")?.findings ?? [];
  const v = t.validation;
  const c = t.confluence;
  return (
    <div className="space-y-2 text-sm">
      {c && (
        <div className="text-xs">
          <span className="text-muted-foreground">Agreement by family group (not a probability): </span>
          {c.groups.map((g, i) => (
            <span key={g.group} title={g.families.join(", ")}>
              {i > 0 && " · "}
              {g.group} <span className={VOTE_TONE[g.vote] ?? "text-muted-foreground"}>{g.vote}</span>
            </span>
          ))}
        </div>
      )}
      <div>
        <div className="text-xs text-muted-foreground">
          Candidate setups (rule triggers; no fill or size assumed: the risk engine decides)
        </div>
        {setups.length === 0 ? (
          <div className="text-xs text-muted-foreground">no signal in the last bars</div>
        ) : (
          <ul className="num text-xs">
            {setups.map((f) => {
              const d = f.details as unknown as SetupDetails;
              return (
                <li key={`${f.name}${f.detected_at}`} title={d.notes.join(" ")}>
                  <span className={d.side === "long" ? "text-ok" : "text-bad"}>{f.name}</span>{" "}
                  <span className={STATUS_TONE[f.status] ?? "text-muted-foreground"}>{f.status}</span>{" "}
                  {(f.detected_at ?? "").slice(0, 10)} · ref {px(d.entry_reference)} · invalid{" "}
                  {f.invalidation_price == null ? "–" : px(f.invalidation_price)} · target{" "}
                  {d.targets.map((x) => px(x.price)).join(" / ")} · R:R after costs{" "}
                  {fmtNum(d.reward_to_risk_after_costs)} · validation{" "}
                  <b>{d.validation.label}</b> · families for/against {d.supporting.length}/
                  {d.contradicting.length} · expires in {d.expires_in_bars} bars
                </li>
              );
            })}
          </ul>
        )}
      </div>
      {v && (
        <details className="text-xs">
          <summary className="cursor-pointer text-muted-foreground">
            Signal-family event study{" "}
            {v.availability === "available"
              ? `(${v.horizon_bars}-bar horizon, Holm over ${v.tests} tests, look-ahead check ${v.lookahead?.identical ? "passed" : "not run"})`
              : `${v.availability}: ${v.reason}`}
          </summary>
          {v.results && (
            <table className="num mt-1">
              <thead className="text-muted-foreground">
                <tr>
                  <th className="pe-3 text-start">family</th>
                  <th className="pe-3 text-start">label</th>
                  <th className="pe-3">n</th>
                  <th className="pe-3">net / trade (95% CI)</th>
                  <th className="pe-3" title="gross return minus unconditional entries (holding without the signal)">
                    vs no signal
                  </th>
                  <th className="pe-3">win rate (95% CI)</th>
                  <th className="pe-3">Holm p</th>
                  <th className="pe-3">MFE / MAE ATR</th>
                </tr>
              </thead>
              <tbody>
                {v.results.map((r) => (
                  <tr key={`${r.family}${r.direction}`} title={r.reason}>
                    <td className="pe-3">{r.family.replace("_", " ")} {r.direction}</td>
                    <td className="pe-3">{r.label.replace("_", " ")}</td>
                    <td className="pe-3">{r.n ?? "–"}</td>
                    <td className="pe-3">
                      {pct(r.net_mean)}
                      {r.net_mean_ci95 && ` (${pct(r.net_mean_ci95[0])}, ${pct(r.net_mean_ci95[1])})`}
                    </td>
                    <td className="pe-3">{pct(r.excess_mean)}</td>
                    <td className="pe-3">
                      {pct(r.win_rate)}
                      {r.win_rate_ci95 && ` (${pct(r.win_rate_ci95[0])}, ${pct(r.win_rate_ci95[1])})`}
                    </td>
                    <td className="pe-3">{fmtNum(r.p_holm)}</td>
                    <td className="pe-3">
                      {r.mfe_atr_median == null ? "–" : `${fmtNum(r.mfe_atr_median)} / ${fmtNum(r.mae_atr_median)}`}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {v.method && <div className="mt-1 text-muted-foreground">{v.method}. {v.survivorship}.</div>}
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
                      {r.structure?.bias_from_breaks && ` · structure ${r.structure.bias_from_breaks}`}
                    </li>
                  ))}
                </ul>
              )}
              {mtf?.alignment &&
                (mtf.alignment.countertrend.length > 0 || mtf.alignment.conflicts.length > 0) && (
                  <div className="text-xs text-warn">
                    {mtf.alignment.countertrend.length > 0 &&
                      `countertrend vs ${mtf.alignment.dominant?.timeframe}: ${mtf.alignment.countertrend.join(", ")}`}
                    {mtf.alignment.conflicts.map((c) => (
                      <div key={c}>{c}</div>
                    ))}
                  </div>
                )}
            </div>
          </div>

          {(t.regime || t.structure) && (
            <div className="grid gap-4 text-sm sm:grid-cols-2">
              {t.regime && <RegimeBox g={t.regime} />}
              {t.structure && <StructureBox s={t.structure} px={px} />}
            </div>
          )}

          {t.zones && t.zones.length > 0 && (
            <div className="text-sm">
              <div className="text-xs text-muted-foreground">
                Support / resistance zones (sources merged; correlated sources count as one family)
              </div>
              <ZoneList zones={t.zones} px={px} />
            </div>
          )}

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

          {(t.vwap || t.volume_profile || t.tradability) && (
            <div className="grid gap-4 text-sm sm:grid-cols-3">
              {t.vwap && <VwapBox v={t.vwap} px={px} />}
              {t.volume_profile && <ProfileBox p={t.volume_profile} px={px} />}
              {t.tradability && <TradabilityBox r={t.tradability} />}
            </div>
          )}

          <div className="grid gap-4 text-sm sm:grid-cols-2">
            {!t.zones?.length && (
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
            )}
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

          {t.modules && <PatternModules modules={t.modules} />}

          {t.fibonacci && <FibBox fib={t.fibonacci} px={px} />}

          {(t.elliott || t.cycles || t.relative) && <AdvancedBox t={t} />}

          {(t.validation || t.confluence) && <SetupsBox t={t} px={px} />}

          {t.indicator_library && t.indicator_library.length > 0 && (
            <details className="text-xs">
              <summary className="cursor-pointer text-muted-foreground">
                Indicator library ({t.indicator_library.length}, by family)
              </summary>
              <table className="num mt-1">
                <tbody>
                  {t.indicator_library.map((i) => (
                    <tr key={`${i.name}${i.params}`}>
                      <td className="pe-4 text-muted-foreground">{i.family.replace("_", " ")}</td>
                      <td className="pe-4">{i.name}</td>
                      <td className="pe-4 text-muted-foreground">{i.params}</td>
                      <td>
                        {i.value == null ? `n/a (needs ${i.warmup} bars or data)` : fmtNum(i.value)}
                        {i.unit}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </details>
          )}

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
