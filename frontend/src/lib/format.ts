/** Number and date formatting. Numbers always render with Latin digits, left-to-right. */

const nf = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 });
const jalali = new Intl.DateTimeFormat("en-US-u-ca-persian", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  timeZone: "Asia/Tehran",
});

export const fmtNum = (n: number | null | undefined) => (n == null ? "—" : nf.format(n));
export const fmtCompact = (n: number | null | undefined) => (n == null ? "—" : compact.format(n));

/** Solar Hijri date (Tehran) as YYYY/MM/DD, e.g. 1405/07/25. */
export function fmtJalali(iso: string | null): string {
  if (!iso) return "—";
  const parts = Object.fromEntries(jalali.formatToParts(new Date(iso)).map((p) => [p.type, p.value]));
  return `${parts.year}/${parts.month}/${parts.day}`;
}

/** Trading date of a daily bar of a session market (keyed at 00:00 UTC) in Solar Hijri. */
export function fmtJalaliDay(iso: string | null): string {
  // Shift to Tehran midday so the calendar day cannot roll over.
  return iso ? fmtJalali(new Date(new Date(iso).getTime() + 9 * 3600_000).toISOString()) : "—";
}

export type PriceUnit = "IRR" | "toman";

/** 1 toman = 10 rials; TSETMC publishes rials. */
export const unitDivisor = (unit: PriceUnit) => (unit === "toman" ? 10 : 1);
