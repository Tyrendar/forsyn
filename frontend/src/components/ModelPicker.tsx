import { Select } from "@/components/ui/input";
import type { ModelChoice, ModelOption, ModelPreferences, ModelRole } from "@/lib/api";

export const ROLE_LABELS: Record<ModelRole, string> = {
  technical: "Technical analyst",
  quantitative: "Quantitative analyst",
  fundamental: "Fundamental analyst",
  forecast: "Forecast analyst (Kronos)",
  board: "Investment board",
};

export const AUTO: ModelPreferences = {
  technical: null,
  quantitative: null,
  fundamental: null,
  forecast: null,
  board: null,
};

const keyOf = (c: ModelChoice | null) => (c ? `${c.provider}\u0000${c.model}` : "");

function optionLabel(o: ModelOption): string {
  const notes: string[] = [o.tier];
  if (o.paid) notes.push("paid");
  if (!o.configured) notes.push("no key");
  else if (!o.confirmed) notes.push(o.provider_status === "ok" ? "not confirmed" : o.provider_status);
  return `${o.provider_name} · ${o.model} (${notes.join(", ")})`;
}

/** One model selector per role. "Auto" keeps best-available routing. A choice is tried first;
 * if it fails, the usual fallback chain answers and the report shows which model did. */
export function ModelPicker({
  roles,
  value,
  options,
  onChange,
}: {
  roles: ModelRole[];
  value: ModelPreferences;
  options: ModelOption[];
  onChange: (v: ModelPreferences) => void;
}) {
  const byKey = new Map(options.map((o) => [keyOf(o), o]));
  return (
    <div className="grid gap-2 sm:grid-cols-2">
      {roles.map((role) => (
        <label key={role} className="block space-y-1 text-sm">
          <span>{ROLE_LABELS[role]}</span>
          <Select
            aria-label={`Model for ${ROLE_LABELS[role]}`}
            className="w-full"
            value={keyOf(value[role])}
            onChange={(e) => {
              const o = byKey.get(e.target.value);
              onChange({ ...value, [role]: o ? { provider: o.provider, model: o.model } : null });
            }}
          >
            <option value="">Auto (best available)</option>
            {options.map((o) => (
              <option key={keyOf(o)} value={keyOf(o)} disabled={!o.selectable || !o.configured}
                title={o.blocked_reason ?? undefined}>
                {optionLabel(o)}
              </option>
            ))}
          </Select>
        </label>
      ))}
    </div>
  );
}
