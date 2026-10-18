import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Chips, CitedList, Plain } from "@/components/Evidence";
import { TradePlanPanel } from "@/components/TradePlanPanel";
import { type AgentRun, type BoardCase, type BoardFinding, type BoardRun, type ModelPreferences, api } from "@/lib/api";
import { cn } from "@/lib/utils";

const DECISION_TONE: Record<string, string> = {
  "BUY / LONG CANDIDATE": "border-ok text-ok",
  "SELL / SHORT CANDIDATE": "border-bad text-bad",
  WAIT: "border-warn text-warn",
  "NO TRADE": "border-muted-foreground text-muted-foreground",
  "ANALYSIS INCOMPLETE": "border-bad text-bad",
};

function CaseCard({ title, c, rebuttal, lookup }: {
  title: string;
  c?: BoardCase;
  rebuttal?: BoardRun["stages"]["bull_rebuttal"];
  lookup: Map<string, string>;
}) {
  if (!c) return null;
  return (
    <div className="space-y-2 rounded border p-3">
      <div className="flex items-baseline justify-between gap-2">
        <div className="text-sm font-medium">{title}</div>
        <span className="text-xs text-muted-foreground">
          confidence {Math.round(c.confidence * 100)}%
          {rebuttal && ` → ${Math.round(rebuttal.revised_confidence * 100)}% after rebuttal`}
        </span>
      </div>
      <p className="text-sm">{c.thesis}</p>
      <CitedList title="Arguments" items={c.arguments} lookup={lookup} />
      <CitedList title="Acknowledged counterpoints" items={c.counterpoints} lookup={lookup} />
      <Plain title="Would be wrong if" items={c.would_be_wrong_if} />
      <CitedList title="Rebuttals" items={rebuttal?.rebuttals} lookup={lookup} />
      <Plain title="Concessions" items={rebuttal?.concessions} />
    </div>
  );
}

function Findings({ title, items, lookup }: { title: string; items?: BoardFinding[]; lookup: Map<string, string> }) {
  if (!items?.length) return null;
  return (
    <div>
      <div className="text-xs font-medium text-muted-foreground">{title}</div>
      <ul className="list-disc ps-4 text-sm">
        {items.map((f) => (
          <li key={f.description}>
            {f.description}
            {f.involves.length > 0 && <span className="text-muted-foreground"> ({f.involves.join(", ")})</span>}
            <Chips ids={f.evidence} lookup={lookup} />
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Adversarial investment board on a completed analysis: bull vs bear, review, clarifications,
 * one rebuttal round and a final synthesis that keeps unresolved disagreements. */
export function BoardPanel({
  analysis,
  instrumentId,
  models,
}: {
  analysis: AgentRun;
  instrumentId: number;
  models?: ModelPreferences;
}) {
  const qc = useQueryClient();
  const key = ["board", analysis.id];
  const board = useQuery({
    queryKey: key,
    queryFn: () => api.boardFor(analysis.id),
    refetchInterval: (q) => (["pending", "running"].includes(q.state.data?.status ?? "") ? 3000 : false),
  });
  const start = useMutation({
    mutationFn: (force: boolean) => api.startBoard(analysis.id, force, models),
    onSuccess: () => qc.invalidateQueries({ queryKey: key }),
  });
  const b = board.data;
  const busy = b != null && ["pending", "running"].includes(b.status);
  const lookup = new Map<string, string>([
    ["technical", "technical analyst report"],
    ["quantitative", "quantitative analyst report"],
    ["fundamental", "fundamental analyst report"],
  ]);
  for (const r of analysis.reports) for (const e of r.evidence?.items ?? []) lookup.set(e.id, e.statement);
  const d = b?.decision;
  const s = d?.synthesis;

  return (
    <div className="space-y-3 border-t pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <CardTitle className="mb-0">Investment board</CardTitle>
        <div className="flex gap-2">
          {(!b || b.status === "incomplete") && (
            <Button onClick={() => start.mutate(false)} disabled={start.isPending}>
              {b ? "Resume board" : "Convene board"}
            </Button>
          )}
          {b && !busy && b.status !== "incomplete" && (
            <Button variant="outline" onClick={() => start.mutate(true)} disabled={start.isPending}>
              Re-convene
            </Button>
          )}
        </div>
      </div>
      <p className="text-xs text-muted-foreground">
        A bull and a bear advocate argue from the analyst reports and source evidence, a reviewer flags
        contradictions and asks the analysts at most 3 questions, each side gets one rebuttal, then a chair
        decides. Agreement between AI models is not treated as proof; disagreements are kept.
      </p>
      {start.error && <p className="text-sm text-bad">{start.error.message}</p>}
      {b && (
        <p className="text-xs text-muted-foreground">
          Board run #{b.id}: {b.status}
          {b.tasks.map((t) => ` · ${t.name} ${t.status}`).join("")}
        </p>
      )}
      {b?.status === "incomplete" && (
        <p className="text-sm text-warn">
          Board incomplete: no AI provider could finish a step. No decision was made. Completed steps are kept;
          use “Resume board” to continue.
        </p>
      )}
      {d && s && (
        <Card className="space-y-2">
          <div className="flex flex-wrap items-center gap-3">
            <span className={cn("rounded border-2 px-2 py-0.5 text-sm font-semibold", DECISION_TONE[d.decision])}>
              {d.decision}
            </span>
            <span className="text-sm text-muted-foreground">
              confidence {Math.round(d.confidence * 100)}% · {s.horizon}
            </span>
          </div>
          <p className="text-sm">{s.summary}</p>
          <CitedList title="Reasoning" items={s.reasoning} lookup={lookup} />
          {s.unresolved_disagreements.length > 0 && (
            <div>
              <div className="text-xs font-medium text-muted-foreground">Unresolved disagreements</div>
              <ul className="list-disc ps-4 text-sm">
                {s.unresolved_disagreements.map((x) => (
                  <li key={x.topic}>
                    <span className="font-medium">{x.topic}:</span> {x.positions.join(" vs ")}
                    <Chips ids={x.evidence} lookup={lookup} />
                    {x.would_resolve && <span className="text-muted-foreground"> Would resolve: {x.would_resolve}</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}
          <Plain title="Key uncertainties" items={s.key_uncertainties} />
          <Plain title="Invalidation conditions" items={s.invalidation_conditions} />
          <Plain title="What would change the decision" items={s.what_would_change_decision} />
          <p className="text-xs text-muted-foreground">
            Board synthesis via {d.provider}/{d.model}. A research decision, not investment advice; any trade
            plan below must still pass the independent risk gate.
          </p>
        </Card>
      )}
      {b?.facts && (
        <Plain title="Checks computed by the app (the board had to address these)" items={b.facts.checks} />
      )}
      {b && (b.stages.bull || b.stages.bear) && (
        <details className="space-y-2" open={!d}>
          <summary className="cursor-pointer text-sm text-muted-foreground">Debate details</summary>
          <div className="grid gap-3 lg:grid-cols-2">
            <CaseCard title="Bull case" c={b.stages.bull} rebuttal={b.stages.bull_rebuttal} lookup={lookup} />
            <CaseCard title="Bear case" c={b.stages.bear} rebuttal={b.stages.bear_rebuttal} lookup={lookup} />
          </div>
          {b.stages.review && (
            <div className="space-y-2">
              <Findings title="Contradictions" items={b.stages.review.contradictions} lookup={lookup} />
              <Findings title="Weak assumptions" items={b.stages.review.weak_assumptions} lookup={lookup} />
              <Plain title="Missing evidence" items={b.stages.review.missing_evidence} />
            </div>
          )}
          {b.stages.clarify && b.stages.clarify.length > 0 && (
            <div>
              <div className="text-xs font-medium text-muted-foreground">Clarifications from the analysts</div>
              <ul className="space-y-1 text-sm">
                {b.stages.clarify.map((c) => (
                  <li key={c.question}>
                    <span className="text-muted-foreground">Q to {c.to}:</span> {c.question}
                    <br />
                    <span className={c.answerable ? "" : "text-warn"}>
                      {c.answerable ? "A:" : "Not answerable from the evidence:"}
                    </span>{" "}
                    {c.answer}
                    <Chips ids={c.evidence} lookup={lookup} />
                  </li>
                ))}
              </ul>
            </div>
          )}
        </details>
      )}
      {d && <TradePlanPanel instrumentId={instrumentId} />}
    </div>
  );
}
