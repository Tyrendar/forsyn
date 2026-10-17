import {
  CandlestickSeries,
  ColorType,
  createChart,
  HistogramSeries,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";
import type { BarPoint } from "@/lib/api";

/** Theme token as rgb(): the chart library cannot parse modern CSS colors such as oklch(). */
function themeColor(name: string, fallback: string): string {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const ctx = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  if (!value || !ctx) return fallback;
  ctx.fillStyle = value;
  ctx.fillRect(0, 0, 1, 1);
  const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data;
  return `rgb(${r}, ${g}, ${b})`;
}

/** Candles plus volume. Volume is drawn only for bars where the source provided it. */
export function PriceChart({ bars }: { bars: BarPoint[] }) {
  const el = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!el.current) return;
    const chart = createChart(el.current, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "transparent" },
        textColor: themeColor("--muted-foreground", "#888"),
      },
      grid: {
        vertLines: { visible: false },
        horzLines: { color: themeColor("--border", "#e5e5e5") },
      },
      timeScale: { timeVisible: true, secondsVisible: false },
      localization: {
        timeFormatter: (t: number) => new Date(t * 1000).toISOString().slice(0, 16).replace("T", " "),
      },
    });
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: "#16a34a",
      downColor: "#dc2626",
      wickUpColor: "#16a34a",
      wickDownColor: "#dc2626",
      borderVisible: false,
    });
    candles.setData(
      bars.map((b) => ({ time: b.t as UTCTimestamp, open: b.o, high: b.h, low: b.l, close: b.c })),
    );
    const withVolume = bars.filter((b) => b.v !== null);
    if (withVolume.length) {
      const volume = chart.addSeries(HistogramSeries, {
        priceScaleId: "vol",
        priceFormat: { type: "volume" },
        color: "rgba(120,120,120,0.35)",
      });
      chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
      volume.setData(withVolume.map((b) => ({ time: b.t as UTCTimestamp, value: b.v as number })));
    }
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [bars]);

  return <div ref={el} className="h-[420px] w-full" data-testid="price-chart" />;
}
