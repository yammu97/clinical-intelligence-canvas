import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  Legend,
} from "recharts";
import PinToDashboard from "./PinToDashboard";
import type { ChartConfigByType } from "../types/charts";

type LineConfig = ChartConfigByType<"line">;
type LinePoint = { x: string } & Record<string, string | number>;

interface LineChartTemplateProps {
  rows: Record<string, unknown>[];
  config: LineConfig;
  sql?: string | null;
  suggestedType?: string;
}

const MAX_CHART_SERIES = 15;

const LINE_COLORS = [
  "#0052CC", "#00875A", "#FF991F", "#DE350B",
  "#6554C0", "#00B8D9", "#FF5630", "#36B37E",
  "#97A0AF", "#253858", "#403294", "#008DA6",
  "#BF2600", "#006644", "#5243AA",
];

/**
 * Transform rows for line chart.
 *
 * Two modes:
 * - With group_field: multiple series (one line per group)
 *   e.g., x=visit, y=value, group=test_name → one line per test
 * - Without group_field: single series
 *   e.g., x=visit, y=avg_value → one line
 */
function transformData(
  rows: Record<string, unknown>[],
  xField: string,
  yField: string,
  groupField?: string,
): { data: LinePoint[]; series: string[] } {
  if (!groupField) {
    // Single series — each row is a data point
    const data: LinePoint[] = rows.map((row) => ({
      x: String(row[xField] ?? ""),
      value: Number(row[yField]) || 0,
    }));
    return { data, series: ["value"] };
  }

  // Multiple series — pivot by group_field
  const groups = new Set<string>();
  const xMap = new Map<string, LinePoint>();

  for (const row of rows) {
    const x = String(row[xField] ?? "");
    const group = String(row[groupField] ?? "Unknown");
    const y = Number(row[yField]) || 0;
    groups.add(group);

    if (!xMap.has(x)) {
      xMap.set(x, { x });
    }
    xMap.get(x)![group] = y;
  }

  // Sort by x value (try numeric first, then string)
  const data = [...xMap.values()].sort((a, b) => {
    const ax = a.x as string;
    const bx = b.x as string;
    const na = parseFloat(ax);
    const nb = parseFloat(bx);
    if (!isNaN(na) && !isNaN(nb)) return na - nb;
    return ax.localeCompare(bx);
  });

  return { data, series: [...groups].sort() };
}

function truncateLabel(label: string, maxLen = 20): string {
  if (label.length <= maxLen) return label;
  return label.slice(0, maxLen - 1) + "\u2026";
}

export default function LineChartTemplate({ rows, config, sql, suggestedType }: LineChartTemplateProps) {
  const { data, series: allSeries } = transformData(
    rows,
    config.x_field,
    config.y_field || "value",
    config.group_field,
  );

  if (data.length === 0) {
    return <div className="empty-state">No data to display.</div>;
  }

  // Cap series to MAX_CHART_SERIES — keep those with highest max values (surfaces outliers)
  const totalSeries = allSeries.length;
  let series = allSeries;
  let chartData = data;
  if (totalSeries > MAX_CHART_SERIES) {
    const maxByGroup = allSeries.map((s) => ({
      name: s,
      max: Math.max(...data.map((d) => Math.abs(Number((d as Record<string, unknown>)[s]) || 0))),
    }));
    maxByGroup.sort((a, b) => b.max - a.max);
    series = maxByGroup.slice(0, MAX_CHART_SERIES).map((g) => g.name);
    // Remove unused series keys from data to reduce payload
    chartData = data.map((d) => {
      const row: Record<string, string | number> = { x: d.x as string };
      for (const s of series) row[s] = d[s];
      return row as LinePoint;
    });
  }

  const tooltipStyle = {
    fontSize: "0.82rem",
    background: "#fff",
    border: "1px solid #EBECF0",
    borderRadius: "6px",
    boxShadow: "0 2px 8px rgba(0,0,0,0.08)",
  };

  return (
    <div className="chart-container">
      <div className="chart-container__header">
        <div>
          <h3 className="chart-container__title">{config.title}</h3>
        </div>
        <div className="chart-container__actions">
          {sql && <PinToDashboard config={config} sql={sql} columns={Object.keys(rows[0] || {})} suggestedType={suggestedType} />}
        </div>
      </div>

      {totalSeries > MAX_CHART_SERIES && (
        <div style={{ fontSize: 12, color: "#505F79", padding: "4px 0" }}>
          Showing top {MAX_CHART_SERIES} of {totalSeries} series (by highest values). Full data in table view.
        </div>
      )}

      <ResponsiveContainer width="100%" height={400}>
        <LineChart data={chartData} margin={{ top: 5, right: 30, left: 10, bottom: 30 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="#EBECF0" />
          <XAxis
            dataKey="x"
            tick={{ fontSize: 11, fill: "#505F79" }}
            tickFormatter={(val: string) => truncateLabel(val)}
            axisLine={{ stroke: "#EBECF0" }}
            angle={data.length > 10 ? -35 : 0}
            textAnchor={data.length > 10 ? "end" : "middle"}
            height={data.length > 10 ? 60 : 30}
          />
          <YAxis
            tick={{ fontSize: 12, fill: "#505F79" }}
            axisLine={{ stroke: "#EBECF0" }}
          />
          <Tooltip contentStyle={tooltipStyle} />
          {series.length > 1 && (
            <Legend wrapperStyle={{ fontSize: "0.78rem", paddingTop: "8px" }} />
          )}
          {series.map((s, idx) => (
            <Line
              key={s}
              type="monotone"
              dataKey={s}
              stroke={
                config.color_map?.[s.toUpperCase()] ??
                config.color_map?.[s] ??
                LINE_COLORS[idx % LINE_COLORS.length]
              }
              strokeWidth={2}
              dot={{ r: 3, fill: "#fff", strokeWidth: 2 }}
              activeDot={{ r: 5 }}
              name={s === "value" ? config.title : s}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
