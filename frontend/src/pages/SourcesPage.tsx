import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { api, type MarketVenue } from "@/lib/api";

function VenueRow({ v }: { v: MarketVenue }) {
  const qc = useQueryClient();
  const check = useMutation({ mutationFn: () => api.checkVenue(v.code) });
  const sync = useMutation({
    mutationFn: () => api.syncVenue(v.code),
    onSettled: () => qc.invalidateQueries({ queryKey: ["marketVenues"] }),
  });

  return (
    <tr className="border-b align-top last:border-0">
      <td className="px-4 py-2">
        <div className="font-medium">{v.name}</div>
        <div className="text-xs text-muted-foreground">
          {v.code} · {v.note}
        </div>
      </td>
      <td className="px-4 py-2">{v.enabled ? "enabled" : "disabled"}</td>
      <td className="px-4 py-2 num">{v.instruments}</td>
      <td className="px-4 py-2">
        {v.enabled && (
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => check.mutate()} disabled={check.isPending}>
              {check.isPending ? "Checking…" : "Check reachability"}
            </Button>
            <Button variant="outline" onClick={() => sync.mutate()} disabled={sync.isPending}>
              {sync.isPending ? "Syncing…" : "Sync instruments"}
            </Button>
          </div>
        )}
        <div role="status" className="mt-1 text-xs">
          {check.data &&
            (check.data.ok ? (
              <span className="text-ok">Reachable ({check.data.latency_ms} ms)</span>
            ) : (
              <span className="text-bad">
                Not reachable ({check.data.error_kind}): {check.data.error}
              </span>
            ))}
          {check.error && <span className="text-bad">{check.error.message}</span>}
          {sync.data && (
            <span className="ms-2 text-muted-foreground">
              Synced {sync.data.total}: {sync.data.created} new, {sync.data.updated} updated,{" "}
              {sync.data.deactivated} deactivated
            </span>
          )}
          {sync.error && <span className="ms-2 text-bad">{sync.error.message}</span>}
        </div>
      </td>
    </tr>
  );
}

export function SourcesPage() {
  const venues = useQuery({ queryKey: ["marketVenues"], queryFn: api.marketVenues });

  return (
    <div className="space-y-4">
      <h1 className="text-lg font-semibold">Data sources</h1>
      <p className="text-sm text-muted-foreground">
        Public, keyless exchange endpoints via CCXT. Venues are enabled with{" "}
        <code>FORSYN_CRYPTO_VENUES</code>; reachability depends on your network or VPN, so check
        it here before relying on a venue.
      </p>
      <Card className="overflow-x-auto p-0">
        {venues.error ? (
          <p className="p-4 text-sm text-bad">{venues.error.message}</p>
        ) : !venues.data ? (
          <p className="p-4 text-sm text-muted-foreground">Loading…</p>
        ) : (
          <table className="w-full text-sm">
            <thead className="border-b text-left text-xs text-muted-foreground">
              <tr>
                <th className="px-4 py-2 font-medium">Venue</th>
                <th className="px-4 py-2 font-medium">Status</th>
                <th className="px-4 py-2 font-medium">Instruments</th>
                <th className="px-4 py-2 font-medium">Actions</th>
              </tr>
            </thead>
            <tbody>
              {venues.data.map((v) => (
                <VenueRow key={v.code} v={v} />
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
