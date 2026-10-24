import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { BoardPanel } from "@/components/BoardPanel";
import { Chips, CitedList, Plain } from "@/components/Evidence";
import { AUTO, ModelPicker, ROLE_LABELS } from "@/components/ModelPicker";
import { type AgentReportRow, type LevelOut, type ModelChoice, type ModelPreferences, api } from "@/lib/api";
import { cn } from "@/lib/utils";

const TITLES = {
  technical: "Technical analyst",
  quantitative: "Quantitative analyst",
  fundamental: "Fundamental analyst",
  forecast: "Forecast analyst (Kronos)",
};
const AGENTS = ["technical", "quantitative", "fundamental", "forecast"] as const;
const RELIABILITY_TONE: Record<string, string> = { demonstrated: "text-ok", weak: "text-warn", none: "text-bad" };
const BIAS_TONE: Record<string, string> = {
  bullish: "text-ok",
  bearish: "text-bad",
  neutral: "text-muted-foreground",
  insufficient_evidence: "text-warn",
};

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

function ReportCard({ row, chosen }: { row: AgentReportRow; chosen?: ModelChoice | null }) {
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
          <span className={cn("text-sm font-medium", row.status === "skipped" ? "text-muted-foreground" : "text-bad")}>
            {row.status === "skipped" ? "skipped" : "analysis incomplete"}
          </span>
        )}
      </div>
      {r ? (
        <>
          <p className="text-sm">{r.summary}</p>
          {r.thesis && <p className="text-sm text-muted-foreground">Thesis: {r.thesis}</p>}
          {r.reliability && (
            <p className="text-sm">
              Forecast reliability (from its measured track record):{" "}
              <span className={cn("font-medium", RELIABILITY_TONE[r.reliability])}>{r.reliability}</span>
              {r.reliability_reason && <span className="text-muted-foreground"> — {r.reliability_reason}</span>}
            </p>
          )}
          <CitedList title="Forecast" items={r.forecast_summary} lookup={lookup} />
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
            {chosen && (chosen.provider !== row.provider || chosen.model !== row.model) &&
              ` (chosen ${chosen.provider}/${chosen.model} was unavailable or failed; fell back)`}
            {row.cached_from != null && " (reused: same evidence as an earlier run)"}. Not investment advice.
          </p>
        </>
      ) : (
        <p className={cn("text-xs", row.status === "skipped" ? "text-muted-foreground" : "text-bad")}>{row.error}</p>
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
  const prefs = useQuery({ queryKey: ["modelPreferences"], queryFn: api.modelPreferences });
  const [models, setModels] = useState<ModelPreferences | null>(null);
  const [showModels, setShowModels] = useState(false);
  const [remember, setRemember] = useState(true);
  useEffect(() => {
    if (models == null && prefs.data) setModels({ ...AUTO, ...prefs.data.preferences });
  }, [prefs.data, models]);
  const current = models ?? AUTO;
  const start = useMutation({
    mutationFn: async (force: boolean) => {
      if (remember && models) {
        qc.setQueryData(["modelPreferences"], await api.saveModelPreferences(models));
      }
      return api.runAgents(id, force, models ?? undefined);
    },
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
          <Button variant="outline" onClick={() => setShowModels(!showModels)} aria-expanded={showModels}>
            Models
          </Button>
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
      {showModels && prefs.data && (
        <div className="space-y-2 rounded border p-3">
          <ModelPicker roles={prefs.data.roles} value={current} options={prefs.data.options} onChange={setModels} />
          <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
            <label className="flex items-center gap-1">
              <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
              Remember as my default
            </label>
            <span>
              Each role tries its chosen model first; if it is unavailable or fails, the best available model
              answers instead and the report says so. Changing a model starts a new run.
            </span>
          </div>
        </div>
      )}
      <p className="text-xs text-muted-foreground">
        Models:{" "}
        {([...AGENTS, "board"] as const)
          .map((role) => `${role === "board" ? "Board" : ROLE_LABELS[role].split(" ")[0]} → ${current[role]?.model ?? "auto"}`)
          .join(" · ")}
      </p>
      {start.error && <p className="text-sm text-bad">{start.error.message}</p>}
      {r && (
        <p className="text-xs text-muted-foreground">
          Run #{r.id}: {r.status}
          {r.tasks.map((t) => ` · ${t.name} ${t.status}`).join("")}
          {r.models && Object.values(r.models).some(Boolean) &&
            ` · chosen for this run: ${AGENTS
              .map((a) => `${a} → ${r.models?.[a]?.model ?? "auto"}`)
              .join(", ")}`}
        </p>
      )}
      {r?.status === "incomplete" && (
        <p className="text-sm text-warn">
          Analysis incomplete: no AI provider could produce a valid report for some analysts. Nothing was
          guessed. Check the AI providers page, then use “Update analysis” to resume.
        </p>
      )}
      <div className="grid gap-4 lg:grid-cols-2 2xl:grid-cols-4">
        {AGENTS.map((agent) => {
          const row = [...(r?.reports ?? [])].reverse().find((x) => x.agent === agent);
          return row ? (
            <ReportCard key={agent} row={row} chosen={r?.models?.[agent]} />
          ) : busy ? (
            <Card key={agent} className="text-sm text-muted-foreground">
              {TITLES[agent]}: working…
            </Card>
          ) : null;
        })}
      </div>
      {r?.status === "completed" && <BoardPanel analysis={r} instrumentId={id} models={current} />}
    </Card>
  );
}
