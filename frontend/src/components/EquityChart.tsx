import { ColorType, createChart, LineSeries, PriceScaleMode, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useRef } from "react";

/** Strategy vs benchmark equity (start = 1), log scale so long histories stay readable. */
export function EquityChart({ points }: { points: { t: number; strategy: number; benchmark: number }[] }) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!el.current) return;
    const chart = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#888" },
      grid: { vertLines: { visible: false }, horzLines: { color: "rgba(128,128,128,0.15)" } },
      rightPriceScale: { mode: PriceScaleMode.Logarithmic },
      timeScale: { timeVisible: false },
    });
    const strat = chart.addSeries(LineSeries, { color: "#2563eb", lineWidth: 2, title: "strategy" });
    const bench = chart.addSeries(LineSeries, { color: "#9ca3af", lineWidth: 1, title: "buy & hold" });
    strat.setData(points.map((p) => ({ time: p.t as UTCTimestamp, value: p.strategy })));
    bench.setData(points.map((p) => ({ time: p.t as UTCTimestamp, value: p.benchmark })));
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [points]);
  return <div ref={el} className="h-[320px] w-full" data-testid="equity-chart" />;
}
