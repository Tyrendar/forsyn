import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { AUTO, ModelPicker } from "@/components/ModelPicker";
import { Card, CardTitle } from "@/components/ui/card";
import { api, type LlmPolicy, type LlmProvider, type ModelPreferences } from "@/lib/api";
import { cn } from "@/lib/utils";

const STATUS_TEXT: Record<string, string> = {
  ok: "reachable",
  forbidden: "blocked (403, often geo-blocking: try with VPN)",
  unreachable: "unreachable (network)",
  timeout: "timed out",
  auth: "key rejected (401)",
  not_configured: "no key set",
  unknown: "not checked yet",
};

function PolicyCard({ policy }: { policy: LlmPolicy }) {
  const used = Object.entries(policy.paid_tokens_24h).filter(([, n]) => n > 0);
  return (
    <Card className="space-y-1 text-sm">
      <CardTitle className="mb-0">Cost policy</CardTitle>
      {policy.free_only ? (
        <p>
          <span className="font-medium text-ok">Free-only mode is on.</span> Paid models are never
          used. To allow them, set <code>FORSYN_LLM_FREE_ONLY=false</code> <em>and</em> list the
          providers in <code>FORSYN_LLM_PAID_PROVIDERS</code> (e.g. <code>["deepseek"]</code>) in{" "}
          <code>.env</code>, then restart.
        </p>
      ) : (
        <p>
          <span className="font-medium text-warn">Paid models allowed</span> for:{" "}
          {policy.paid_providers_enabled.join(", ") || "no provider (none listed)"} · cap{" "}
          {policy.paid_daily_token_cap.toLocaleString()} tokens per provider per 24h ·{" "}
          {policy.prefer_free ? "free models are tried first" : "best answers first (paid may be used before free)"}
        </p>
      )}
      {used.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Paid tokens (24h): {used.map(([c, n]) => `${c} ${n.toLocaleString()}`).join(" · ")}
        </p>
      )}
      {policy.config_errors.map((e) => (
        <p key={e} className="text-xs text-bad">
          Ignored config: {e}
        </p>
      ))}
    </Card>
  );
}

function ProviderCard({ p }: { p: LlmProvider }) {
  const tone = p.status === "ok" ? "text-ok" : p.status === "not_configured" ? "text-muted-foreground" : "text-bad";
  return (
    <Card className="space-y-2">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <CardTitle className="mb-0">
          {p.name}
          {p.custom && <span className="ms-2 text-xs font-normal text-muted-foreground">(custom)</span>}
        </CardTitle>
        <span className={cn("text-sm font-medium", tone)}>{STATUS_TEXT[p.status] ?? p.status}</span>
      </div>
      <p className="text-xs text-muted-foreground">
        {p.free_note}
        {p.data_use && ` ${p.data_use}`}
      </p>
      {!p.configured && (
        <p className="text-xs">
          Set <code>{p.key_env}</code>
          {p.extra_env.map((e) => (
            <span key={e}>
              {" "}
              and <code>{e}</code>
            </span>
          ))}{" "}
          in <code>.env</code> (backend only, never in the browser)
          {p.keys_url && (
            <>
              {" "}
              ·{" "}
              <a href={p.keys_url} target="_blank" rel="noreferrer noopener" className="underline">
                get a free key
              </a>
            </>
          )}
          , then restart the backend.
        </p>
      )}
      {p.detail && p.status !== "not_configured" && (
        <p className="text-xs text-muted-foreground">
          {p.detail} · checked {p.checked_at?.slice(0, 16).replace("T", " ")} UTC
        </p>
      )}
      {p.models.length > 0 && (
        <table className="num w-full text-xs">
          <thead className="text-left text-muted-foreground">
            <tr>
              <th className="pe-3 font-medium">Model</th>
              <th className="pe-3 font-medium">Tier</th>
              <th className="pe-3 font-medium">Limits (documented)</th>
              <th className="pe-3 font-medium">Confirmed</th>
              <th className="font-medium">24h calls / errors</th>
            </tr>
          </thead>
          <tbody>
            {p.models.map((m) => (
              <tr key={m.id}>
                <td className="pe-3">
                  {m.id}
                  {m.paid && <span className="ms-1 rounded bg-warn/20 px-1 text-warn">paid</span>}
                </td>
                <td className="pe-3">{m.tier}</td>
                <td className="pe-3">
                  {m.rpm ? `${m.rpm}/min` : "—"} · {m.rpd ? `${m.rpd}/day` : "—"}
                </td>
                <td className={cn("pe-3", m.verified ? "text-ok" : "text-muted-foreground")}>
                  {m.verified ? "yes" : "no"}
                  {m.circuit_open && <span className="text-warn"> (paused after failures)</span>}
                </td>
                <td>
                  {m.usage_24h.calls} / {m.usage_24h.errors}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}

/** Default model per role (also editable from "Models" on an instrument page). */
function DefaultModelsCard() {
  const qc = useQueryClient();
  const prefs = useQuery({ queryKey: ["modelPreferences"], queryFn: api.modelPreferences });
  const [value, setValue] = useState<ModelPreferences | null>(null);
  useEffect(() => {
    if (prefs.data) setValue({ ...AUTO, ...prefs.data.preferences });
  }, [prefs.data]);
  const save = useMutation({
    mutationFn: (v: ModelPreferences) => api.saveModelPreferences(v),
    onSuccess: (d) => qc.setQueryData(["modelPreferences"], d),
  });
  if (!prefs.data || !value) return null;
  return (
    <Card className="space-y-2">
      <CardTitle className="mb-0">Default models per role</CardTitle>
      <p className="text-xs text-muted-foreground">
        Pick a model for each analyst and for the investment board, or leave Auto. A chosen model is tried
        first; if it is unavailable or fails, the best available model answers and the report says so.
        Models marked "not confirmed" were not seen in the last provider check (Re-check providers).
      </p>
      <ModelPicker roles={prefs.data.roles} value={value} options={prefs.data.options} onChange={setValue} />
      <div className="flex items-center gap-3">
        <Button onClick={() => save.mutate(value)} disabled={save.isPending}>
          Save defaults
        </Button>
        {save.isSuccess && <span className="text-sm text-ok">Saved.</span>}
        {save.error && <span className="text-sm text-bad">{save.error.message}</span>}
      </div>
    </Card>
  );
}

export function ProvidersPage() {
  const qc = useQueryClient();
  const providers = useQuery({ queryKey: ["llmProviders"], queryFn: api.llmProviders });
  const calls = useQuery({ queryKey: ["llmCalls"], queryFn: api.llmCalls });
  const policy = useQuery({ queryKey: ["llmPolicy"], queryFn: api.llmPolicy });
  const check = useMutation({
    mutationFn: api.llmCheck,
    onSuccess: (data) => qc.setQueryData(["llmProviders"], data),
  });
  const [runId, setRunId] = useState<number | null>(null);
  const start = useMutation({ mutationFn: api.runSelftest, onSuccess: (r) => setRunId(r.id) });
  const run = useQuery({
    queryKey: ["workflow", runId],
    queryFn: () => api.workflow(runId as number),
    enabled: runId != null,
    refetchInterval: (q) => (["pending", "running"].includes(q.state.data?.status ?? "pending") ? 1500 : false),
  });
  const resume = useMutation({
    mutationFn: () => api.resumeWorkflow(runId as number),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["workflow", runId] }),
  });
  const list = check.data ?? providers.data;
  const usable = (list ?? []).filter((p) => p.status === "ok" && p.models.some((m) => m.verified));

  return (
    <div className="space-y-4">
      <h1 className="text-lg font-semibold">AI providers</h1>
      <p className="text-sm text-muted-foreground">
        Free tiers by default. Analysis tasks use the best reachable model and fall back
        automatically. Paid models need an explicit opt-in (see Cost policy). You can add any
        OpenAI-compatible provider via <code>FORSYN_LLM_CUSTOM_PROVIDERS</code>.
        Connected or disconnected a VPN? Re-check so blocked providers are picked up or skipped.
        Calculations never depend on these models; without any provider, AI analysis is marked
        incomplete instead of guessed.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Button onClick={() => check.mutate()} disabled={check.isPending}>
          {check.isPending ? "Checking…" : "Re-check providers"}
        </Button>
        <Button variant="outline" onClick={() => start.mutate()} disabled={start.isPending}>
          Run self-test
        </Button>
        <span role="status" className="text-sm">
          {list &&
            (usable.length ? (
              <span className="text-ok">Usable now: {usable.map((p) => p.name).join(", ")}</span>
            ) : (
              <span className="text-warn">No usable provider: AI analysis will be marked incomplete.</span>
            ))}
        </span>
      </div>
      {check.error && <p className="text-sm text-bad">{check.error.message}</p>}
      {policy.data && <PolicyCard policy={policy.data} />}
      <DefaultModelsCard />

      {run.data && (
        <Card>
          <CardTitle>
            Self-test #{run.data.id}: {run.data.status}
          </CardTitle>
          <ul className="text-sm">
            {run.data.tasks.map((t) => (
              <li key={t.name} className={cn(t.status === "failed" && "text-bad", t.status === "completed" && "text-ok")}>
                {t.name}: {t.status}
                {t.provider && ` via ${t.provider} / ${t.model}`}
                {t.attempts > 1 && ` (attempt ${t.attempts})`}
                {t.output && "sum_correct" in t.output && ` · answer correct: ${String(t.output.sum_correct)}`}
                {t.error && <span className="block text-xs">{t.error.slice(0, 300)}</span>}
              </li>
            ))}
          </ul>
          {run.data.status === "incomplete" && (
            <Button variant="outline" className="mt-2" onClick={() => resume.mutate()} disabled={resume.isPending}>
              Resume (re-runs only unfinished steps)
            </Button>
          )}
        </Card>
      )}

      {providers.error && <p className="text-sm text-bad">{providers.error.message}</p>}
      <div className="grid gap-4 lg:grid-cols-2">
        {list?.map((p) => (
          <ProviderCard key={p.code} p={p} />
        ))}
      </div>

      <details className="text-xs">
        <summary className="cursor-pointer text-muted-foreground">Recent calls / failover log ({calls.data?.length ?? 0})</summary>
        <table className="num mt-2">
          <tbody>
            {calls.data?.map((c) => (
              <tr key={`${c.at}${c.model}`} className={cn(c.status !== "ok" && "text-bad")}>
                <td className="pe-3">{c.at.slice(0, 19).replace("T", " ")}</td>
                <td className="pe-3">{c.task}</td>
                <td className="pe-3">
                  {c.provider} / {c.model}
                </td>
                <td className="pe-3">{c.status === "ok" ? `ok ${c.latency_ms} ms, ${c.tokens} tok` : `${c.error_kind} (${c.http_status ?? "—"})`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  );
}
