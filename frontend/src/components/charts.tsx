import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { fmtMetric, fmtTime } from "../format";

const SERIES = ["var(--color-series-1)", "var(--color-series-2)", "var(--color-series-3)", "var(--color-series-4)"];

export interface Series {
  name: string;
  points: [number, number][];
}

/** Time-series chart for real Prometheus points ([unix_seconds, value]). */
export function TimeSeriesChart({
  series,
  metric,
  height = 180,
  markers = [],
}: {
  series: Series[];
  metric: string;
  height?: number;
  markers?: Array<{ ts: number; label: string }>;
}) {
  const byTs = new Map<number, Record<string, number>>();
  for (const s of series) {
    for (const [ts, v] of s.points) {
      const row = byTs.get(ts) ?? { ts };
      row[s.name] = v;
      byTs.set(ts, row);
    }
  }
  const data = [...byTs.values()].sort((a, b) => a.ts - b.ts);
  if (!data.length) {
    return (
      <div className="flex items-center justify-center text-[12px] text-ink-3" style={{ height }}>
        No samples in this window
      </div>
    );
  }
  return (
    <ResponsiveContainer width="100%" height={height}>
      <LineChart data={data} margin={{ top: 6, right: 8, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="var(--color-line)" strokeDasharray="2 4" vertical={false} />
        <XAxis
          dataKey="ts"
          type="number"
          domain={["dataMin", "dataMax"]}
          tickFormatter={(v: number) => fmtTime(v)}
          stroke="var(--color-ink-3)"
          tick={{ fontSize: 10 }}
          tickLine={false}
          axisLine={{ stroke: "var(--color-line)" }}
          minTickGap={40}
        />
        <YAxis
          width={62}
          stroke="var(--color-ink-3)"
          tick={{ fontSize: 10 }}
          tickLine={false}
          axisLine={false}
          tickFormatter={(v: number) => fmtMetric(metric, v)}
        />
        <Tooltip
          contentStyle={{
            background: "var(--color-surface-3)",
            border: "1px solid var(--color-line)",
            borderRadius: 4,
            fontSize: 12,
          }}
          labelFormatter={(v) => fmtTime(Number(v))}
          formatter={(v, name) => [fmtMetric(metric, Number(v)), String(name)]}
        />
        {markers.map((m) => (
          <ReferenceLine key={m.label} x={m.ts} stroke="var(--color-warn)" strokeDasharray="3 3" label={{ value: m.label, fill: "var(--color-warn)", fontSize: 10, position: "insideTopLeft" }} />
        ))}
        {series.map((s, i) => (
          <Line
            key={s.name}
            type="monotone"
            dataKey={s.name}
            stroke={SERIES[i % SERIES.length]}
            strokeWidth={1.6}
            dot={false}
            isAnimationActive={false}
            connectNulls
          />
        ))}
      </LineChart>
    </ResponsiveContainer>
  );
}
