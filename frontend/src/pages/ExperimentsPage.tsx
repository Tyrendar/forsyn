import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { api, type Experiment } from "@/lib/api";
import { cn } from "@/lib/utils";

const KINDS = ["", "timeseries", "volforecast", "portfolio", "cointegration", "backtest"];

function fmt(v: unknown): string {
  if (typeof v === "number") return Math.abs(v) >= 1e-3 || v === 0 ? v.toPrecision(4) : v.toExponential(2);
  return v == null ? "–" : String(v);
}

function Row({ e }: { e: Experiment }) {
  const qc = useQueryClient();
  const rerun = useMutation({ mutationFn: () => api.rerunExperiment(e.id), onSuccess: () => qc.invalidateQueries({ queryKey: ["experiments"] }) });
  const cmp = rerun.data?.comparison;
  return (
    <tr className="align-top">
      <td className="pe-3">{e.kind === "backtest" ? `backtest #${e.id}` : `#${e.id}`}{e.rerun_of ? ` (re-run of #${e.rerun_of})` : ""}</td>
      <td className="pe-3">{e.kind}</td>
      <td className="max-w-48 break-all pe-3 text-muted-foreground">{JSON.stringify(e.params).slice(0, 80)}</td>
      <td className="whitespace-nowrap pe-3">{e.data_start.slice(0, 10)} – {e.data_end.slice(0, 10)} ({e.n_obs})</td>
      <td className="pe-3">{e.code_version ?? "–"}</td>
      <td className="min-w-64 pe-3">{Object.entries(e.summary).slice(0, 6).map(([k, v]) => `${k} ${fmt(v)}`).join(" · ")}</td>
      <td>
        {e.kind !== "backtest" && (
          <Button variant="outline" disabled={rerun.isPending} onClick={() => rerun.mutate()}>{rerun.isPending ? "…" : "Re-run"}</Button>
        )}
        {rerun.error && <div className="text-bad">{rerun.error.message}</div>}
        {cmp && (
          <div className={cn("mt-1", cmp.reproduced ? "text-ok" : "text-warn")}>
            {cmp.reproduced ? "reproduced" : `${Object.keys(cmp.differences).length} difference(s)`}
            {!cmp.data_range_same && " · data changed"}{cmp.code_changed && " · code changed"}
          </div>
        )}
      </td>
    </tr>
  );
}

/** Stored analysis runs (and backtests): inputs, data range, code version, key results, re-run. */
export function ExperimentsPage() {
  const [kind, setKind] = useState("");
  const q = useQuery({ queryKey: ["experiments", kind], queryFn: () => api.experiments(kind || undefined) });
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <CardTitle>Experiments</CardTitle>
        <Select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="kind">
          {KINDS.map((k) => <option key={k} value={k}>{k || "all kinds"}</option>)}
        </Select>
      </div>
      <p className="text-xs text-muted-foreground">
        Every statistics, volatility, portfolio and cointegration run is stored with its inputs, data range and code version.
        Re-run repeats it on the same data range and compares the key numbers.
      </p>
      {q.error && <p className="text-sm text-bad">{q.error.message}</p>}
      {q.data && q.data.length === 0 && <p className="text-sm text-muted-foreground">No runs stored yet.</p>}
      {q.data && q.data.length > 0 && (
        <div className="overflow-x-auto">
          <table className="num text-xs" data-testid="experiments">
            <thead className="text-muted-foreground">
              <tr><th className="pe-3 text-start">run</th><th className="pe-3 text-start">kind</th><th className="pe-3 text-start">inputs</th>
                <th className="pe-3 text-start">data</th><th className="pe-3 text-start">code</th><th className="pe-3 text-start">key results</th><th /></tr>
            </thead>
            <tbody>{q.data.map((e) => <Row key={`${e.kind}-${e.id}`} e={e} />)}</tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
