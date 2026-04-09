import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  Legend,
} from "recharts";
import PinToDashboard from "./PinToDashboard";
import type { BarType, ChartConfigByType } from "../types/charts";

export interface VisualConfig {
  type: string;
  x_field: string;
  stack_field?: string;
  y_field?: string;
  group_field?: string;
  value_field?: string | null;
  title: string;
  subtitle?: string;
  suggestion: string;
  insight?: string;
  color_map?: Record<string, string>;
  color_field?: string;
  label_field?: string;
  reference_lines?: { axis: "x" | "y"; value: number; label?: string; color?: string }[];
  quadrant_labels?: Record<string, string>;
  colors?: Record<string, string>;
  configurable?: Record<string, unknown>;
}

interface BarChartTemplateProps {
  rows: Record<string, unknown>[];
  config: ChartConfigByType<BarType>;
  sql?: string | null;
  suggestedType?: string;
}

const AUTO_COLORS = [
  "#0052CC", "#00875A", "#FF991F", "#DE350B",
  "#6554C0", "#00B8D9", "#FF5630", "#36B37E",
  "#97A0AF", "#253858",
];

const BAR_TYPES = new Set(["stacked_bar", "grouped_bar", "horizontal_bar", "vertical_bar"]);

/**
 * Transform flat rows into grouped data for bar chart.
 * Works with or without a stack/group field.
 */
function transformData(
  rows: Record<string, unknown>[],
  xField: string,
  stackField?: string,
  valueField?: string | null,
) {
  // No grouping — simple bar chart (count or sum by x_field)
  if (!stackField) {
    const counts = new Map<string, number>();
    for (const row of rows) {
      const x = String(row[xField] ?? "Unknown");
      let val = 1;
      if (valueField && row[valueField] != null) {
        val = Number(row[valueField]) || 1;
      }
      counts.set(x, (counts.get(x) || 0) + val);
    }
    const data = [...counts.entries()]
      .map(([cat, value]) => ({ category: cat, value, _total: value }))
      .sort((a, b) => b._total - a._total);
    return { data, stackValues: ["value"] };
  }

  // With grouping — stacked or grouped
  const groupMap = new Map<string, Map<string, number>>();
  const stackValues = new Set<string>();

  for (const row of rows) {
    const x = String(row[xField] ?? "Unknown");
    const stack = String(row[stackField] ?? "Unknown");
    stackValues.add(stack);

    let val = 1;
    if (valueField && row[valueField] != null) {
      val = Number(row[valueField]) || 1;
    }

    if (!groupMap.has(x)) {
      groupMap.set(x, new Map());
    }
    const stackMap = groupMap.get(x)!;
    stackMap.set(stack, (stackMap.get(stack) || 0) + val);
  }

  const sorted = [...groupMap.entries()]
    .map(([x, stackMap]) => {
      const entry: Record<string, string | number> = { category: x };
      let total = 0;
      for (const [stack, count] of stackMap) {
        entry[stack] = count;
        total += count;
      }
      entry._total = total;
      return entry;
    })
    .sort((a, b) => (b._total as number) - (a._total as number));

  return { data: sorted, stackValues: [...stackValues].sort() };
}

function truncateLabel(label: string, maxLen = 35): string {
  if (label.length <= maxLen) return label;
  return label.slice(0, maxLen - 1) + "\u2026";
}

function formatStackName(name: string): string {
  if (name === "value") return "Count";
  return name.charAt(0).toUpperCase() + name.slice(1).toLowerCase();
}

export default function BarChartTemplate({ rows, config, sql, suggestedType }: BarChartTemplateProps) {
  const { data, stackValues } = transformData(
    rows, config.x_field, config.stack_field, config.value_field,
  );

  if (data.length === 0) {
    return <div className="empty-state">No data to display.</div>;
  }

  // Layout: horizontal bars (layout="vertical" in Recharts) vs vertical bars
  const isHorizontal = config.type !== "vertical_bar";

  // Stacking: stacked_bar and horizontal_bar stack; grouped_bar and vertical_bar don't
  const isStacked = config.type === "stacked_bar" || config.type === "horizontal_bar";

  const chartHeight = isHorizontal
    ? Math.max(300, data.length * 36)
    : Math.max(300, 400);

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

      <div style={{ overflowY: isHorizontal ? "auto" : undefined, maxHeight: isHorizontal ? 520 : undefined }}>
        <ResponsiveContainer width="100%" height={chartHeight}>
          {isHorizontal ? (
            <BarChart data={data} layout="vertical" margin={{ top: 5, right: 30, left: 10, bottom: 5 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#EBECF0" />
              <XAxis type="number" tick={{ fontSize: 12, fill: "#505F79" }} axisLine={{ stroke: "#EBECF0" }} />
              <YAxis
                type="category"
                dataKey="category"
                width={250}
                tick={{ fontSize: 11, fill: "#505F79" }}
                tickFormatter={(val: string) => truncateLabel(val)}
                axisLine={{ stroke: "#EBECF0" }}
              />
              <Tooltip contentStyle={tooltipStyle} />
              <Legend wrapperStyle={{ fontSize: "0.78rem", paddingTop: "8px" }} />
              {stackValues.map((val, idx) => (
                <Bar
                  key={val}
                  dataKey={val}
                  stackId={isStacked ? "stack" : undefined}
                  fill={
                    config.color_map?.[val.toUpperCase()] ??
                    config.color_map?.[val] ??
                    AUTO_COLORS[idx % AUTO_COLORS.length]
                  }
                  name={formatStackName(val)}
                />
              ))}
            </BarChart>
          ) : (
            <BarChart data={data} margin={{ top: 5, right: 30, left: 10, bottom: 60 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#EBECF0" />
              <XAxis
                dataKey="category"
                tick={{ fontSize: 11, fill: "#505F79" }}
                tickFormatter={(val: string) => truncateLabel(val, 20)}
                axisLine={{ stroke: "#EBECF0" }}
                angle={-35}
                textAnchor="end"
                height={70}
              />
              <YAxis type="number" tick={{ fontSize: 12, fill: "#505F79" }} axisLine={{ stroke: "#EBECF0" }} />
              <Tooltip contentStyle={tooltipStyle} />
              <Legend wrapperStyle={{ fontSize: "0.78rem", paddingTop: "8px" }} />
              {stackValues.map((val, idx) => (
                <Bar
                  key={val}
                  dataKey={val}
                  stackId={isStacked ? "stack" : undefined}
                  fill={
                    config.color_map?.[val.toUpperCase()] ??
                    config.color_map?.[val] ??
                    AUTO_COLORS[idx % AUTO_COLORS.length]
                  }
                  name={formatStackName(val)}
                />
              ))}
            </BarChart>
          )}
        </ResponsiveContainer>
      </div>
    </div>
  );
}

export { BAR_TYPES };
