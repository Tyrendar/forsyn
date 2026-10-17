import type * as React from "react";
import { cn } from "@/lib/utils";

export function Button({
  className,
  variant = "default",
  ...props
}: React.ComponentProps<"button"> & { variant?: "default" | "outline" }) {
  return (
    <button
      type="button"
      className={cn(
        "inline-flex h-8 items-center justify-center rounded-md px-3 text-sm font-medium",
        "disabled:pointer-events-none disabled:opacity-50",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/30",
        variant === "default"
          ? "bg-primary text-primary-foreground hover:bg-primary/90"
          : "border bg-card hover:bg-muted",
        className,
      )}
      {...props}
    />
  );
}
