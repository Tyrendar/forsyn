import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

/** Backend/database status: ok, degraded (API up, a component down) or unreachable. */
export function HealthIndicator() {
  const { data, isError, isPending } = useQuery({
    queryKey: ["health"],
    queryFn: api.health,
    refetchInterval: 30_000,
    retry: false,
  });

  let tone = "bg-muted-foreground";
  let label = "Checking…";
  if (isError) {
    tone = "bg-bad";
    label = "API unreachable";
  } else if (!isPending && data) {
    const down = Object.entries(data.components)
      .filter(([, c]) => !c.ok)
      .map(([name]) => name);
    tone = down.length ? "bg-warn" : "bg-ok";
    label = down.length ? `Degraded: ${down.join(", ")} down` : `API ok · v${data.version}`;
  }

  return (
    <span role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
      <span aria-hidden className={cn("size-2 rounded-full", tone)} />
      {label}
    </span>
  );
}
