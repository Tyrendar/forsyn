import { useQuery } from "@tanstack/react-query";
import { useDeferredValue, useState } from "react";
import { Link } from "react-router";
import { Card } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { type AssetClass, api } from "@/lib/api";

const ASSET_CLASSES: AssetClass[] = ["equity", "etf", "metal", "forex", "crypto", "index"];

export function InstrumentsPage() {
  const [q, setQ] = useState("");
  const [assetClass, setAssetClass] = useState<AssetClass | "">("");
  const query = useDeferredValue(q.trim());

  const { data, error, isPending } = useQuery({
    queryKey: ["instruments", query, assetClass],
    queryFn: () => api.instruments(query, assetClass || undefined),
  });

  return (
    <div className="space-y-4">
      <h1 className="text-lg font-semibold">Instruments</h1>
      <div className="flex flex-col gap-2 sm:flex-row">
        <Input
          aria-label="Search instruments"
          placeholder="Search symbol or name (English or فارسی)"
          value={q}
          maxLength={64}
          dir="auto"
          onChange={(e) => setQ(e.target.value)}
        />
        <Select
          aria-label="Asset class"
          value={assetClass}
          onChange={(e) => setAssetClass(e.target.value as AssetClass | "")}
        >
          <option value="">All asset classes</option>
          {ASSET_CLASSES.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </Select>
      </div>

      <Card className="overflow-x-auto p-0">
        {error ? (
          <p className="p-4 text-sm text-bad">Could not load instruments: {error.message}</p>
        ) : isPending ? (
          <p className="p-4 text-sm text-muted-foreground">Loading…</p>
        ) : data.items.length === 0 ? (
          <p className="p-4 text-sm text-muted-foreground">
            {query || assetClass
              ? "No instruments match this search."
              : "No instruments yet. Sync a venue on the Data sources page to add them."}
          </p>
        ) : (
          <table className="w-full text-sm">
            <thead className="border-b text-left text-xs text-muted-foreground">
              <tr>
                <th className="px-4 py-2 font-medium">Symbol</th>
                <th className="px-4 py-2 font-medium">Name</th>
                <th className="px-4 py-2 font-medium">Venue</th>
                <th className="px-4 py-2 font-medium">Class</th>
                <th className="px-4 py-2 font-medium">Quote ccy</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((i) => (
                <tr key={i.id} className="border-b last:border-0">
                  <td className="px-4 py-2 font-medium">
                    <Link to={`/instruments/${i.id}`} className="hover:underline">
                      <bdi>{i.symbol}</bdi>
                    </Link>
                  </td>
                  <td className="px-4 py-2">
                    {i.name}
                    {i.name_fa && (
                      <span dir="rtl" lang="fa" className="ms-2 text-muted-foreground">
                        {i.name_fa}
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-2">{i.venue.code}</td>
                  <td className="px-4 py-2">
                    {i.asset_class} · {i.instrument_type}
                  </td>
                  <td className="px-4 py-2">{i.quote_currency}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
      {data && data.total > data.items.length && (
        <p className="text-xs text-muted-foreground">
          Showing <span className="num">{data.items.length}</span> of{" "}
          <span className="num">{data.total}</span>. Refine the search to narrow results.
        </p>
      )}
    </div>
  );
}
