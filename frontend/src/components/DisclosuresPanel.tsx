import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { api, fmtUtc } from "@/lib/api";

/** Only https links on codal.ir are rendered as links (defence in depth; the API filters too). */
export function safeCodalUrl(url: string | null): string | null {
  if (!url) return null;
  try {
    const u = new URL(url);
    const ok = u.protocol === "https:" && (u.hostname === "codal.ir" || u.hostname.endsWith(".codal.ir"));
    return ok ? u.href : null;
  } catch {
    return null;
  }
}

/** Official Codal filings for an Iranian instrument, newest first. */
export function DisclosuresPanel({ id }: { id: number }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["disclosures", id], queryFn: () => api.disclosures(id) });
  const refresh = useMutation({
    mutationFn: () => api.refreshDisclosures(id, 2),
    onSettled: () => qc.invalidateQueries({ queryKey: ["disclosures", id] }),
  });
  const items = list.data?.items ?? [];

  return (
    <Card>
      <div className="mb-2 flex items-center justify-between gap-2">
        <CardTitle className="mb-0">Disclosures (Codal)</CardTitle>
        <Button variant="outline" onClick={() => refresh.mutate()} disabled={refresh.isPending}>
          {refresh.isPending ? "Fetching…" : "Fetch latest"}
        </Button>
      </div>
      {refresh.error && <p className="mb-2 text-xs text-bad">{refresh.error.message}</p>}
      {refresh.data && (
        <p role="status" className="mb-2 text-xs text-muted-foreground">
          Stored {refresh.data.stored} of {refresh.data.total_at_source} filings on Codal (newest
          first).
        </p>
      )}
      {list.error ? (
        <p className="text-sm text-bad">{list.error.message}</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No disclosures stored yet. Use “Fetch latest” to load recent filings from Codal.
        </p>
      ) : (
        <ul dir="rtl" lang="fa" className="divide-y text-sm">
          {items.map((d) => (
            <li key={d.tracing_no} className="flex flex-wrap items-baseline gap-x-3 py-2">
              <span className="num text-xs text-muted-foreground">{d.published_at_jalali}</span>
              {safeCodalUrl(d.url) ? (
                <a href={safeCodalUrl(d.url) ?? undefined} target="_blank" rel="noreferrer noopener" className="hover:underline">
                  {d.title}
                </a>
              ) : (
                <span>{d.title}</span>
              )}
              {safeCodalUrl(d.excel_url) && (
                <a
                  href={safeCodalUrl(d.excel_url) ?? undefined}
                  target="_blank"
                  rel="noreferrer noopener"
                  className="text-xs text-muted-foreground hover:underline"
                >
                  Excel
                </a>
              )}
            </li>
          ))}
        </ul>
      )}
      {items.length > 0 && (
        <p className="mt-2 text-xs text-muted-foreground">
          Source: codal.ir · retrieved {fmtUtc(items[0].retrieved_at)} · times shown as published
          (Tehran, Solar Hijri). {list.data?.note}
        </p>
      )}
    </Card>
  );
}
