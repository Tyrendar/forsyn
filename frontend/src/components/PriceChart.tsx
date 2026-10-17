import {
  CandlestickSeries,
  ColorType,
  createChart,
  createSeriesMarkers,
  HistogramSeries,
  LineSeries,
  LineStyle,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";
import type { BarPoint, Point } from "@/lib/api";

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

export interface Overlay {
  key: string;
  color: string;
  points: Point[];
  dashed?: boolean;
}

export interface ChartLevel {
  price: number;
  kind: "support" | "resistance";
  label: string;
}

export interface ChartMarker {
  t: number;
  direction: "up" | "down";
  text: string;
}

interface Props {
  bars: BarPoint[];
  overlays?: Overlay[];
  levels?: ChartLevel[];
  markers?: ChartMarker[];
  rsi?: Point[];
  /** Divide overlay/level prices by this (e.g. rial -> toman display). */
  scale?: number;
}

const ts = (t: number) => t as UTCTimestamp;

/** Candles + volume, with optional indicator overlays, S/R lines, breakout markers, RSI pane. */
export function PriceChart({ bars, overlays = [], levels = [], markers = [], rsi, scale = 1 }: Props) {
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
    candles.setData(bars.map((b) => ({ time: ts(b.t), open: b.o, high: b.h, low: b.l, close: b.c })));

    const withVolume = bars.filter((b) => b.v !== null);
    if (withVolume.length) {
      const volume = chart.addSeries(HistogramSeries, {
        priceScaleId: "vol",
        priceFormat: { type: "volume" },
        color: "rgba(120,120,120,0.35)",
      });
      chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
      volume.setData(withVolume.map((b) => ({ time: ts(b.t), value: b.v as number })));
    }

    for (const o of overlays) {
      const line = chart.addSeries(LineSeries, {
        color: o.color,
        lineWidth: 1,
        lineStyle: o.dashed ? LineStyle.Dashed : LineStyle.Solid,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
      });
      line.setData(o.points.map((p) => ({ time: ts(p.t), value: p.v / scale })));
    }
    for (const lv of levels) {
      candles.createPriceLine({
        price: lv.price / scale,
        color: lv.kind === "support" ? "#16a34a" : "#dc2626",
        lineStyle: LineStyle.Dotted,
        lineWidth: 1,
        axisLabelVisible: true,
        title: lv.label,
      });
    }
    if (markers.length) {
      createSeriesMarkers(
        candles,
        [...markers]
          .sort((a, b) => a.t - b.t)
          .map((m) => ({
            time: ts(m.t),
            position: m.direction === "up" ? "belowBar" : "aboveBar",
            shape: m.direction === "up" ? "arrowUp" : "arrowDown",
            color: m.direction === "up" ? "#16a34a" : "#dc2626",
            text: m.text,
          })),
      );
    }
    if (rsi?.length) {
      const pane = chart.addSeries(
        LineSeries,
        { color: "#7c3aed", lineWidth: 1, priceLineVisible: false },
        1,
      );
      pane.setData(rsi.map((p) => ({ time: ts(p.t), value: p.v })));
      for (const v of [30, 70]) {
        pane.createPriceLine({ price: v, color: "#999", lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: false, title: "" });
      }
      chart.panes()[1]?.setHeight(110);
    }
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [bars, overlays, levels, markers, rsi, scale]);

  return <div ref={el} className="h-[520px] w-full" data-testid="price-chart" />;
}
