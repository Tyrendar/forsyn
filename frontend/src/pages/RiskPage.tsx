import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { type RiskSettings, api } from "@/lib/api";

type NumKey = Exclude<keyof RiskSettings, "capital" | "allow_short">;
const FIELDS: { key: NumKey; label: string; hint: string }[] = [
  { key: "risk_per_trade_pct", label: "Risk per trade (% of capital)", hint: "Max loss at the stop, incl. costs. 0–10." },
  { key: "max_position_pct", label: "Max position (% of capital)", hint: "Max notional of one position." },
  { key: "max_total_exposure_pct", label: "Max total exposure (% of capital)", hint: "All open positions together." },
  { key: "max_leverage", label: "Max leverage (x)", hint: "1 = none. Spot and stocks are always capped at 1." },
  { key: "min_reward_risk", label: "Min reward-to-risk (after costs)", hint: "Measured to the first target." },
  { key: "max_adv_pct", label: "Max % of 20-day avg traded value", hint: "Liquidity cap per position." },
  { key: "entry_valid_bars", label: "Entry valid for (sessions)", hint: "Cancel if not filled. Optional." },
  { key: "max_holding_bars", label: "Max holding (sessions)", hint: "Time-based exit. Optional." },
  { key: "max_portfolio_var_pct", label: "Max portfolio VaR (% of capital)", hint: "99%, one period, paper book + new plan. Optional." },
  { key: "max_portfolio_es_pct", label: "Max portfolio ES (% of capital)", hint: "99% expected shortfall. Optional." },
  { key: "max_concentration_pct", label: "Max single-name share (%)", hint: "Net delta exposure of one underlying, share of all names. Optional." },
];

const toText = (c: Record<string, number>) =>
  Object.entries(c).map(([k, v]) => `${k}=${v}`).join(", ");

function parseCapital(text: string): Record<string, number> {
  const out: Record<string, number> = {};
  for (const part of text.split(/[,\n]/).map((p) => p.trim()).filter(Boolean)) {
    const [k, v] = part.split("=").map((x) => x.trim());
    out[k.toUpperCase()] = Number(v);
  }
  return out;
}

/** User risk limits. Nothing is pre-filled: the risk gate vetoes every plan until these are set. */
export function RiskPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["riskSettings"], queryFn: api.riskSettings });
  const [form, setForm] = useState<Record<string, string>>({});
  const [capital, setCapital] = useState("");
  const [allowShort, setAllowShort] = useState(false);
  useEffect(() => {
    const s = q.data?.settings;
    if (!s) return;
    setForm(Object.fromEntries(FIELDS.map((f) => [f.key, s[f.key] == null ? "" : String(s[f.key])])));
    setCapital(toText(s.capital));
    setAllowShort(s.allow_short);
  }, [q.data]);
  const save = useMutation({
    mutationFn: () =>
      api.saveRiskSettings({
        ...(Object.fromEntries(
          FIELDS.map((f) => [f.key, form[f.key]?.trim() ? Number(form[f.key]) : null]),
        ) as Pick<RiskSettings, NumKey>),
        capital: parseCapital(capital),
        allow_short: allowShort,
      }),
    onSuccess: (r) => qc.setQueryData(["riskSettings"], r),
  });
  const missing = q.data
    ? q.data.required.filter((k) => q.data.settings[k as NumKey] == null)
    : [];

  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Risk settings</h1>
      <p className="text-sm text-muted-foreground">
        These limits size every paper trade plan and drive the independent risk gate. Nothing is pre-filled:
        until you set them, the gate vetoes every plan. They apply to research and paper trading only.
      </p>
      {missing.length > 0 && (
        <p className="text-sm text-warn">Not configured yet: {missing.join(", ")}.</p>
      )}
      <Card className="space-y-3">
        <CardTitle className="mb-0">Limits</CardTitle>
        <label className="block space-y-1 text-sm">
          <span>Paper capital per quote currency</span>
          <Input
            value={capital}
            placeholder="e.g. USDT=10000, IRR=5000000000"
            onChange={(e) => setCapital(e.target.value)}
          />
          <span className="text-xs text-muted-foreground">
            Plans are sized in the instrument's quote currency. Iranian prices are in rials (IRR).
          </span>
        </label>
        <div className="grid gap-3 md:grid-cols-2">
          {FIELDS.map((f) => (
            <label key={f.key} className="block space-y-1 text-sm">
              <span>{f.label}</span>
              <Input
                type="number"
                step="any"
                aria-label={f.label}
                value={form[f.key] ?? ""}
                onChange={(e) => setForm({ ...form, [f.key]: e.target.value })}
              />
              <span className="text-xs text-muted-foreground">{f.hint}</span>
            </label>
          ))}
        </div>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={allowShort} onChange={(e) => setAllowShort(e.target.checked)} />
          Allow short plans (only where the venue supports shorting)
        </label>
        <div className="flex items-center gap-3">
          <Button onClick={() => save.mutate()} disabled={save.isPending}>
            Save
          </Button>
          {save.isSuccess && <span className="text-sm text-ok">Saved.</span>}
          {save.error && <span className="text-sm text-bad">{save.error.message}</span>}
        </div>
      </Card>
    </div>
  );
}
