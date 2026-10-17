import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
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
              {sync.data.calendar_days != null &&
                `; trading calendar: ${sync.data.calendar_days} days`}
            </span>
          )}
          {sync.error && <span className="ms-2 text-bad">{sync.error.message}</span>}
        </div>
        {v.enabled && v.code === "yahoo" && <AddSymbol code={v.code} />}
      </td>
    </tr>
  );
}

/** Vendors without a full instrument list (Yahoo): add any supported symbol. */
function AddSymbol({ code }: { code: string }) {
  const qc = useQueryClient();
  const [symbol, setSymbol] = useState("");
  const add = useMutation({
    mutationFn: () => api.addInstrument(code, symbol.trim()),
    onSuccess: () => {
      setSymbol("");
      qc.invalidateQueries({ queryKey: ["marketVenues"] });
    },
  });
  return (
    <form
      className="mt-2 flex gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        if (symbol.trim()) add.mutate();
      }}
    >
      <Input
        aria-label={`Add ${code} symbol`}
        placeholder="Symbol, e.g. MSFT, VOO, GBPUSD=X, SI=F"
        value={symbol}
        maxLength={32}
        onChange={(e) => setSymbol(e.target.value)}
        className="h-8 max-w-64"
      />
      <Button type="submit" variant="outline" disabled={add.isPending || !symbol.trim()}>
        {add.isPending ? "Adding…" : "Add"}
      </Button>
      <span role="status" className="self-center text-xs">
        {add.error && <span className="text-bad">{add.error.message}</span>}
        {add.data && (
          <Link to={`/instruments/${add.data.id}`} className="text-ok hover:underline">
            Added {add.data.symbol} ({add.data.name})
          </Link>
        )}
      </span>
    </form>
  );
}

function CodalRow() {
  const check = useMutation({ mutationFn: api.checkCodal });
  return (
    <tr>
      <td className="px-4 py-2">
        <div className="font-medium">Codal</div>
        <div className="text-xs text-muted-foreground">
          codal · official disclosures of TSE/IFB issuers (fetched per instrument)
        </div>
      </td>
      <td className="px-4 py-2">enabled</td>
      <td className="px-4 py-2 text-muted-foreground">—</td>
      <td className="px-4 py-2">
        <Button variant="outline" onClick={() => check.mutate()} disabled={check.isPending}>
          {check.isPending ? "Checking…" : "Check reachability"}
        </Button>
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
        Public, keyless endpoints: crypto exchanges via CCXT (enable with{" "}
        <code>FORSYN_CRYPTO_VENUES</code>) and Iranian markets via TSETMC and Codal (
        <code>FORSYN_IRAN_MARKETS</code>). Reachability depends on your network and VPN: Iranian
        sources may need the VPN <em>off</em>. Check here before relying on a source.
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
              {venues.data.some((v) => v.code === "TSE" && v.enabled) && <CodalRow />}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
