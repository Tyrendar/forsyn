import { Card, CardTitle } from "@/components/ui/card";
import type { QuantStats } from "@/lib/api";

const pct = (x: number | null | undefined, d = 1) => (x == null ? "—" : `${(x * 100).toFixed(d)}%`);
const num = (x: number | null | undefined, d = 2) => (x == null ? "—" : x.toFixed(d));

/** Historical return/risk of holding the instrument; describes the past, predicts nothing. */
export function QuantPanel({ q }: { q: QuantStats }) {
  const s = q.sharpe;
  const [v95, v99] = q.tail_risk ?? [];
  return (
    <Card className="space-y-2">
      <CardTitle className="mb-0">Historical risk &amp; return (buy and hold)</CardTitle>
      {q.warnings.map((w) => (
        <p key={w} className="text-xs text-warn">⚠ {w}</p>
      ))}
      {q.distribution && (
        <div className="num grid gap-x-6 gap-y-1 text-sm sm:grid-cols-3">
          <div>Annual return {pct(q.annualized_return)}</div>
          <div>Volatility {pct(q.volatility)}</div>
          <div>
            Sharpe {num(s?.value)}
            {s?.ci95 && <span className="text-muted-foreground"> [{num(s.ci95[0])}, {num(s.ci95[1])}]</span>}
          </div>
          <div>Max drawdown {pct(q.drawdown?.max_drawdown)}</div>
          <div>
            VaR 95% {pct(v95?.var_historical, 2)} · ES {pct(v95?.es_historical, 2)}
          </div>
          <div>
            VaR 99% {pct(v99?.var_historical, 2)} · ES {pct(v99?.es_historical, 2)}
          </div>
          <div>
            Skew {num(q.distribution.skew)} · excess kurtosis {num(q.distribution.excess_kurtosis)}
          </div>
          <div>
            {q.beta?.benchmark
              ? `Beta vs ${q.beta.benchmark} ${num(q.beta.beta)} (ρ ${num(q.beta.correlation)})`
              : `Beta: ${q.beta?.reason ?? "—"}`}
          </div>
          <div className="text-muted-foreground">
            {q.distribution.n} returns · VaR/ES per bar, historical
          </div>
        </div>
      )}
      {!!q.data_breaks?.excluded.length && (
        <details className="text-xs text-muted-foreground">
          <summary>
            Excluded data breaks ({q.data_breaks.excluded.length}):{" "}
            {q.data_breaks.excluded.map((e) => e.date.slice(0, 10)).join(", ")}
          </summary>
          <p className="mt-1">{q.data_breaks.rule}</p>
          <ul className="num mt-1">
            {q.data_breaks.excluded.map((e) => (
              <li key={e.date}>
                {e.date.slice(0, 10)} log return {pct(e.log_return)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </Card>
  );
}
