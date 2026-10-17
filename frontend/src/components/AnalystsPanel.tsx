import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { type AgentReportRow, type CitedOut, type LevelOut, api } from "@/lib/api";
import { cn } from "@/lib/utils";

const TITLES = { technical: "Technical analyst", quantitative: "Quantitative analyst", fundamental: "Fundamental analyst" };
const BIAS_TONE: Record<string, string> = {
  bullish: "text-ok",
  bearish: "text-bad",
  neutral: "text-muted-foreground",
  insufficient_evidence: "text-warn",
};

function Chips({ ids, lookup }: { ids: string[]; lookup: Map<string, string> }) {
  return (
    <>
      {ids.map((id) => (
        <span
          key={id}
          title={lookup.get(id) ?? "unknown evidence"}
          className="ms-1 cursor-help rounded border px-1 font-mono text-[10px] text-muted-foreground"
        >
          {id}
        </span>
      ))}
    </>
  );
}

function CitedList({ title, items, lookup }: { title: string; items?: CitedOut[]; lookup: Map<string, string> }) {
  if (!items?.length) return null;
  return (
    <div>
      <div className="text-xs font-medium text-muted-foreground">{title}</div>
      <ul className="list-disc ps-4 text-sm">
        {items.map((c) => (
          <li key={c.text}>
            {c.text}
            <Chips ids={c.evidence} lookup={lookup} />
          </li>
        ))}
      </ul>
    </div>
  );
}

function Levels({ title, items, lookup }: { title: string; items?: LevelOut[]; lookup: Map<string, string> }) {
  if (!items?.length) return null;
  return (
    <div>
      <div className="text-xs font-medium text-muted-foreground">{title}</div>
      <ul className="num list-disc ps-4 text-sm">
        {items.map((l) => (
          <li key={l.description}>
            {l.price != null && <span className="font-medium">{l.price.toLocaleString()} </span>}
            {l.description}
            <Chips ids={l.evidence} lookup={lookup} />
          </li>
        ))}
      </ul>
    </div>
  );
}

function Plain({ title, items }: { title: string; items?: string[] }) {
  if (!items?.length) return null;
  return (
    <div>
      <div className="text-xs font-medium text-muted-foreground">{title}</div>
      <ul className="list-disc ps-4 text-sm">
        {items.map((x) => (
          <li key={x}>{x}</li>
        ))}
      </ul>
    </div>
  );
}

function ReportCard({ row }: { row: AgentReportRow }) {
  const lookup = new Map((row.evidence?.items ?? []).map((e) => [e.id, e.statement]));
  const r = row.report;
  return (
    <Card className="space-y-2">
      <div className="flex items-baseline justify-between gap-2">
        <CardTitle className="mb-0">{TITLES[row.agent]}</CardTitle>
        {r ? (
          <span className={cn("text-sm font-medium", BIAS_TONE[r.bias])}>
            {r.bias.replace("_", " ")} · confidence {Math.round(r.confidence * 100)}% · {r.horizon}
          </span>
        ) : (
          <span className="text-sm font-medium text-bad">analysis incomplete</span>
        )}
      </div>
      {r ? (
        <>
          <p className="text-sm">{r.summary}</p>
          {r.thesis && <p className="text-sm text-muted-foreground">Thesis: {r.thesis}</p>}
          {r.trend_by_timeframe && Object.keys(r.trend_by_timeframe).length > 0 && (
            <p className="text-xs text-muted-foreground">
              {Object.entries(r.trend_by_timeframe).map(([tf, v]) => `${tf}: ${v}`).join(" · ")}
            </p>
          )}
          <CitedList title="Key points" items={r.key_points} lookup={lookup} />
          <Levels title="Entry candidates" items={r.entry_candidates} lookup={lookup} />
          <Levels title="Stop-loss candidates" items={r.stop_candidates} lookup={lookup} />
          <Levels title="Targets" items={r.targets} lookup={lookup} />
          <CitedList title="Statistical evidence" items={r.statistical_evidence} lookup={lookup} />
          <CitedList title="Probabilities (from evidence)" items={r.probability_statements} lookup={lookup} />
          {r.robustness && <p className="text-sm text-muted-foreground">Robustness: {r.robustness}</p>}
          <CitedList title="Catalysts" items={r.catalysts} lookup={lookup} />
          <CitedList title="Risks" items={r.risks} lookup={lookup} />
          <Plain title="Invalidation conditions" items={r.invalidation_conditions} />
          <Plain title="Missing information" items={r.missing_information} />
          <Plain title="Model limitations" items={r.model_limitations} />
          <Plain title="Liquidity concerns" items={r.liquidity_concerns} />
          <details className="text-xs">
            <summary className="cursor-pointer text-muted-foreground">
              Evidence this analyst saw ({row.evidence?.items.length ?? 0} items)
            </summary>
            <ul className="mt-1 space-y-0.5">
              {row.evidence?.items.map((e) => (
                <li key={e.id}>
                  <span className="font-mono">{e.id}</span> {e.statement}{" "}
                  <span className="text-muted-foreground">({e.source})</span>
                </li>
              ))}
            </ul>
          </details>
          <p className="text-xs text-muted-foreground">
            AI interpretation of calculated evidence via {row.provider}/{row.model}
            {row.cached_from != null && " (reused: same evidence as an earlier run)"}. Not investment advice.
          </p>
        </>
      ) : (
        <p className="text-xs text-bad">{row.error}</p>
      )}
    </Card>
  );
}

/** Specialist AI analysts: independent reports on deterministic evidence. */
export function AnalystsPanel({ id }: { id: number }) {
  const qc = useQueryClient();
  const latest = useQuery({ queryKey: ["agentRuns", id], queryFn: () => api.agentRuns(id) });
  const [runId, setRunId] = useState<number | null>(null);
  useEffect(() => {
    if (runId == null && latest.data?.[0]) setRunId(latest.data[0].id);
  }, [latest.data, runId]);
  const start = useMutation({
    mutationFn: (force: boolean) => api.runAgents(id, force),
    onSuccess: (r) => {
      setRunId(r.id);
      qc.invalidateQueries({ queryKey: ["agentRun", r.id] });
    },
  });
  const run = useQuery({
    queryKey: ["agentRun", runId],
    queryFn: () => api.agentRun(runId as number),
    enabled: runId != null,
    refetchInterval: (q) => (["pending", "running"].includes(q.state.data?.status ?? "") ? 2000 : false),
  });
  const r = run.data;
  const busy = r != null && ["pending", "running"].includes(r.status);

  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <CardTitle className="mb-0">AI analysts</CardTitle>
        <div className="flex gap-2">
          <Button onClick={() => start.mutate(false)} disabled={start.isPending || busy}>
            {busy ? "Analysing…" : r ? "Update analysis" : "Run AI analysts"}
          </Button>
          {r && !busy && (
            <Button variant="outline" onClick={() => start.mutate(true)} disabled={start.isPending}>
              Re-run
            </Button>
          )}
        </div>
      </div>
      <p className="text-xs text-muted-foreground">
        Three analysts work independently, each seeing only its own evidence pack computed by the app.
        Every claim cites evidence (hover the ids). Uses the AI providers configured on the AI providers page.
      </p>
      {start.error && <p className="text-sm text-bad">{start.error.message}</p>}
      {r && (
        <p className="text-xs text-muted-foreground">
          Run #{r.id}: {r.status}
          {r.tasks.map((t) => ` · ${t.name} ${t.status}`).join("")}
        </p>
      )}
      {r?.status === "incomplete" && (
        <p className="text-sm text-warn">
          Analysis incomplete: no AI provider could produce a valid report for some analysts. Nothing was
          guessed. Check the AI providers page, then use “Update analysis” to resume.
        </p>
      )}
      <div className="grid gap-4 xl:grid-cols-3">
        {(["technical", "quantitative", "fundamental"] as const).map((agent) => {
          const row = [...(r?.reports ?? [])].reverse().find((x) => x.agent === agent);
          return row ? (
            <ReportCard key={agent} row={row} />
          ) : busy ? (
            <Card key={agent} className="text-sm text-muted-foreground">
              {TITLES[agent]}: working…
            </Card>
          ) : null;
        })}
      </div>
    </Card>
  );
}
