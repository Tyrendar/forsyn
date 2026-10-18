import type { CitedOut } from "@/lib/api";

/** Evidence-id chips: hover shows the cited fact. */
export function Chips({ ids, lookup }: { ids: string[]; lookup: Map<string, string> }) {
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

export function CitedList({ title, items, lookup }: { title: string; items?: CitedOut[]; lookup: Map<string, string> }) {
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

export function Plain({ title, items }: { title: string; items?: string[] }) {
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
