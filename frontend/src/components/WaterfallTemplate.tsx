import { useMemo } from "react";
import Plot from "react-plotly.js";

export interface WaterfallConfig {
  type: string;
  title: string;
  x_field: string;
  y_field: string;
  color_field?: string;
  colors?: Record<string, string>;
  threshold_lines?: { value: number; label: string; color: string }[];
}

interface WaterfallTemplateProps {
  rows: Record<string, unknown>[];
  config: WaterfallConfig;
}

const DEFAULT_COLORS: Record<string, string> = {
  CR: "#006644",
  "Complete Response (CR)": "#006644",
  PR: "#36B37E",
  "Partial Response (PR)": "#36B37E",
  SD: "#0052CC",
  "Stable Disease (SD)": "#0052CC",
  PD: "#DE350B",
  "Progressive Disease (PD)": "#DE350B",
  NE: "#97A0AF",
};

export default function WaterfallTemplate({ rows, config }: WaterfallTemplateProps) {
  const { sortedData, barColors } = useMemo(() => {
    const data = rows
      .map((row) => ({
        subject: String(row[config.x_field] || ""),
        value: Number(row[config.y_field]) || 0,
        category: config.color_field ? String(row[config.color_field] || "NE") : "",
      }))
      .filter((d) => d.subject && !isNaN(d.value))
      .sort((a, b) => a.value - b.value);

    const allColors = { ...DEFAULT_COLORS, ...config.colors };
    const colors = data.map((d) => {
      if (d.category && allColors[d.category]) return allColors[d.category];
      return d.value <= -30 ? "#36B37E" : d.value >= 20 ? "#DE350B" : "#0052CC";
    });

    return { sortedData: data, barColors: colors };
  }, [rows, config]);

  if (sortedData.length === 0) {
    return <div className="empty-state">No tumor response data available.</div>;
  }

  // RECIST threshold lines
  const thresholds = config.threshold_lines || [
    { value: -30, label: "PR threshold (-30%)", color: "#36B37E" },
    { value: 20, label: "PD threshold (+20%)", color: "#DE350B" },
  ];

  const shapes: Partial<Plotly.Shape>[] = thresholds.map((t) => ({
    type: "line",
    x0: -0.5,
    x1: sortedData.length - 0.5,
    y0: t.value,
    y1: t.value,
    line: { color: t.color, width: 1.5, dash: "dash" },
  }));

  const annotations: Partial<Plotly.Annotations>[] = thresholds.map((t) => ({
    x: sortedData.length - 1,
    y: t.value,
    text: t.label,
    showarrow: false,
    font: { size: 9, color: t.color },
    xanchor: "right" as const,
    yshift: t.value < 0 ? -12 : 12,
  }));

  // Build legend from unique categories
  const legendCategories = [...new Set(sortedData.map((d) => d.category).filter(Boolean))];
  const allColors = { ...DEFAULT_COLORS, ...config.colors };

  const plotHeight = 400;

  const layout: Partial<Plotly.Layout> = {
    showlegend: false,
    xaxis: {
      title: { text: "Subjects (sorted by best response)" },
      showticklabels: false,
      zeroline: false,
      gridcolor: "#EBECF0",
    },
    yaxis: {
      title: { text: "Best % Change from Baseline" },
      zeroline: true,
      zerolinecolor: "#091E42",
      zerolinewidth: 1,
      gridcolor: "#EBECF0",
      ticksuffix: "%",
    },
    margin: { l: 60, r: 20, t: 20, b: 50 },
    height: plotHeight,
    plot_bgcolor: "#fff",
    paper_bgcolor: "#fff",
    font: { family: "Open Sans, sans-serif", color: "#091E42" },
    shapes,
    annotations,
    hovermode: "closest",
  };

  const trace: Plotly.Data = {
    type: "bar",
    x: sortedData.map((_, i) => i),
    y: sortedData.map((d) => d.value),
    marker: { color: barColors },
    hovertext: sortedData.map(
      (d) => `${d.subject}<br>${d.value.toFixed(1)}%${d.category ? `<br>${d.category}` : ""}`,
    ),
    hoverinfo: "text",
  } as Plotly.Data;

  return (
    <div className="chart-container">
      <div className="chart-container__header">
        <div>
          <h3 className="chart-container__title">{config.title}</h3>
        </div>
      </div>

      {/* Legend */}
      {legendCategories.length > 0 && (
        <div style={{
          display: "flex", flexWrap: "wrap", gap: 12, padding: "8px 0",
          borderBottom: "1px solid #EBECF0", marginBottom: 8,
        }}>
          {legendCategories.map((cat) => (
            <div key={cat} style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 11, color: "#505F79" }}>
              <span style={{ display: "inline-block", width: 12, height: 12, background: allColors[cat] || "#97A0AF", borderRadius: 2 }} />
              <span>{cat}</span>
            </div>
          ))}
        </div>
      )}

      <Plot
        data={[trace]}
        layout={layout}
        config={{ displayModeBar: false, responsive: true }}
        style={{ width: "100%" }}
      />
    </div>
  );
}
