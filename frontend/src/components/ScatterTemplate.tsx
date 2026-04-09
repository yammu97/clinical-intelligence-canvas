import { useMemo } from "react";
import Plot from "react-plotly.js";

interface ReferenceLine {
  axis: "x" | "y";
  value: number;
  label?: string;
  color?: string;
}

export interface ScatterConfig {
  type: string;
  title: string;
  x_field: string;
  y_field: string;
  x_title?: string;
  y_title?: string;
  color_field?: string;
  label_field?: string;
  reference_lines?: ReferenceLine[];
  quadrant_labels?: Record<string, string>;
  configurable?: {
    show_labels_in_quadrant?: string;
    show_quadrant_labels?: boolean;
    show_quadrant_fills?: boolean;
    quadrant_colors?: Record<string, string>;
    scale?: "log" | "linear";
    footnote?: string | null;
  };
  colors?: Record<string, string>;
  color_map?: Record<string, string>;
  suggestion?: string;
  insight?: string;
}

interface ScatterTemplateProps {
  rows: Record<string, unknown>[];
  config: ScatterConfig;
}

const AUTO_COLORS = [
  "#0052CC", "#00875A", "#FF991F", "#DE350B", "#6554C0",
  "#00B8D9", "#FF5630", "#36B37E", "#FFAB00", "#403294",
];

// Default quadrant fill colors (subtle pastels)
const DEFAULT_QUADRANT_FILLS: Record<string, string> = {
  lower_left: "rgba(54, 179, 126, 0.06)",   // green tint — Normal
  lower_right: "rgba(255, 171, 0, 0.06)",    // amber tint — Temple's
  upper_left: "rgba(0, 82, 204, 0.06)",      // blue tint — Cholestasis
  upper_right: "rgba(222, 53, 11, 0.08)",    // red tint — Hy's Law
};

export default function ScatterTemplate({ rows, config }: ScatterTemplateProps) {
  const isLog = config.configurable?.scale === "log";

  const { traces, xRange, yRange, quadrantCounts } = useMemo(() => {
    const allColors = { ...config.colors, ...config.color_map };
    const xVals: number[] = [];
    const yVals: number[] = [];

    // Group rows by color_field
    const groups = new Map<string, { x: number[]; y: number[]; labels: string[]; hoverTexts: string[] }>();

    for (const row of rows) {
      const xVal = Number(row[config.x_field]);
      const yVal = Number(row[config.y_field]);
      if (isNaN(xVal) || isNaN(yVal)) continue;
      // Skip non-positive values for log scale
      if (isLog && (xVal <= 0 || yVal <= 0)) continue;

      xVals.push(xVal);
      yVals.push(yVal);

      const group = config.color_field ? String(row[config.color_field] || "Other") : "All";
      const label = config.label_field ? String(row[config.label_field] || "") : "";

      if (!groups.has(group)) {
        groups.set(group, { x: [], y: [], labels: [], hoverTexts: [] });
      }
      const g = groups.get(group)!;
      g.x.push(xVal);
      g.y.push(yVal);
      g.labels.push(label);

      const parts: string[] = [];
      if (label) parts.push(label);
      parts.push(`${config.x_title || config.x_field}: ${xVal.toFixed(2)}`);
      parts.push(`${config.y_title || config.y_field}: ${yVal.toFixed(2)}`);
      if (config.color_field && row[config.color_field]) {
        parts.push(`${config.color_field}: ${row[config.color_field]}`);
      }
      g.hoverTexts.push(parts.join("<br>"));
    }

    // Determine which points show text labels (e.g., Hy's Law quadrant)
    const showQuadrant = config.configurable?.show_labels_in_quadrant;
    const xThreshold = config.reference_lines?.find((r) => r.axis === "x")?.value;
    const yThreshold = config.reference_lines?.find((r) => r.axis === "y")?.value;

    // Count points per quadrant (only when quadrant_labels exist)
    const counts: Record<string, number> = {};
    if (config.quadrant_labels && xThreshold != null && yThreshold != null) {
      counts.upper_right = xVals.filter((x, i) => x > xThreshold && yVals[i] > yThreshold).length;
      counts.upper_left = xVals.filter((x, i) => x <= xThreshold && yVals[i] > yThreshold).length;
      counts.lower_right = xVals.filter((x, i) => x > xThreshold && yVals[i] <= yThreshold).length;
      counts.lower_left = xVals.filter((x, i) => x <= xThreshold && yVals[i] <= yThreshold).length;
    }

    const plotTraces: Plotly.Data[] = [];
    let colorIdx = 0;

    for (const [groupName, g] of groups) {
      const color = allColors[groupName] || AUTO_COLORS[colorIdx % AUTO_COLORS.length];
      colorIdx++;

      let textLabels: string[] | undefined;
      let textPosition: string | undefined;
      if (showQuadrant && xThreshold != null && yThreshold != null) {
        textLabels = g.x.map((x, i) => {
          const inQuadrant =
            (showQuadrant === "upper_right" && x > xThreshold && g.y[i] > yThreshold) ||
            (showQuadrant === "upper_left" && x < xThreshold && g.y[i] > yThreshold) ||
            (showQuadrant === "lower_right" && x > xThreshold && g.y[i] < yThreshold) ||
            (showQuadrant === "lower_left" && x < xThreshold && g.y[i] < yThreshold);
          return inQuadrant ? g.labels[i] : "";
        });
        textPosition = "top right";
      }

      plotTraces.push({
        type: "scatter",
        mode: textLabels ? "markers+text" : "markers",
        x: g.x,
        y: g.y,
        text: textLabels || g.labels,
        textposition: (textPosition || "top right") as string,
        textfont: { size: 9, color: "#505F79" },
        hovertext: g.hoverTexts,
        hoverinfo: "text",
        name: groupName,
        marker: {
          color,
          size: 8,
          opacity: 0.8,
          line: { color: "#fff", width: 0.5 },
        },
      } as Plotly.Data);
    }

    // Compute ranges with padding (log-aware)
    let computedXRange: [number, number];
    let computedYRange: [number, number];

    if (isLog && xVals.length > 0 && yVals.length > 0) {
      const xMinLog = Math.log10(Math.min(...xVals));
      const xMaxLog = Math.log10(Math.max(...xVals));
      const yMinLog = Math.log10(Math.min(...yVals));
      const yMaxLog = Math.log10(Math.max(...yVals));
      const xPadLog = (xMaxLog - xMinLog) * 0.1 || 0.3;
      const yPadLog = (yMaxLog - yMinLog) * 0.1 || 0.3;
      computedXRange = [xMinLog - xPadLog, xMaxLog + xPadLog];
      computedYRange = [yMinLog - yPadLog, yMaxLog + yPadLog];
    } else {
      const xMin = Math.min(...xVals, 0);
      const xMax = Math.max(...xVals);
      const yMin = Math.min(...yVals, 0);
      const yMax = Math.max(...yVals);
      const xPad = (xMax - xMin) * 0.1 || 1;
      const yPad = (yMax - yMin) * 0.1 || 1;
      computedXRange = [xMin - xPad, xMax + xPad];
      computedYRange = [yMin - yPad, yMax + yPad];
    }

    return {
      traces: plotTraces,
      xRange: computedXRange,
      yRange: computedYRange,
      quadrantCounts: counts,
    };
  }, [rows, config, isLog]);

  if (traces.length === 0) {
    return <div className="empty-state">No data available for scatter plot.</div>;
  }

  // ── Build Plotly shapes ──

  const xThreshold = config.reference_lines?.find((r) => r.axis === "x")?.value;
  const yThreshold = config.reference_lines?.find((r) => r.axis === "y")?.value;
  const shapes: Partial<Plotly.Shape>[] = [];

  // Quadrant background fills (only when configured)
  if (config.configurable?.show_quadrant_fills && xThreshold != null && yThreshold != null) {
    const qColors = { ...DEFAULT_QUADRANT_FILLS, ...config.configurable?.quadrant_colors };
    // For log axes, range is in log10 — convert to data values for shapes
    const xMin = isLog ? Math.pow(10, xRange[0]) : xRange[0];
    const xMax = isLog ? Math.pow(10, xRange[1]) : xRange[1];
    const yMin = isLog ? Math.pow(10, yRange[0]) : yRange[0];
    const yMax = isLog ? Math.pow(10, yRange[1]) : yRange[1];

    const quads = [
      { key: "lower_left", x0: xMin, x1: xThreshold, y0: yMin, y1: yThreshold },
      { key: "lower_right", x0: xThreshold, x1: xMax, y0: yMin, y1: yThreshold },
      { key: "upper_left", x0: xMin, x1: xThreshold, y0: yThreshold, y1: yMax },
      { key: "upper_right", x0: xThreshold, x1: xMax, y0: yThreshold, y1: yMax },
    ];
    for (const q of quads) {
      shapes.push({
        type: "rect",
        x0: q.x0, x1: q.x1, y0: q.y0, y1: q.y1,
        fillcolor: qColors[q.key] || "rgba(0,0,0,0)",
        line: { width: 0 },
        layer: "below",
      });
    }
  }

  // Reference lines
  for (const ref of config.reference_lines || []) {
    shapes.push({
      type: "line",
      x0: ref.axis === "x" ? ref.value : (isLog ? Math.pow(10, xRange[0]) : xRange[0]),
      x1: ref.axis === "x" ? ref.value : (isLog ? Math.pow(10, xRange[1]) : xRange[1]),
      y0: ref.axis === "y" ? ref.value : (isLog ? Math.pow(10, yRange[0]) : yRange[0]),
      y1: ref.axis === "y" ? ref.value : (isLog ? Math.pow(10, yRange[1]) : yRange[1]),
      line: { color: ref.color || "#505F79", width: 1.5, dash: "dash" },
    });
  }

  // ── Build annotations ──

  const annotations: Partial<Plotly.Annotations>[] = [];

  // Reference line labels at edge of plot
  for (const ref of (config.reference_lines || []).filter((r) => r.label)) {
    const xEdge = isLog ? Math.pow(10, xRange[1]) : xRange[1];
    const yEdge = isLog ? Math.pow(10, yRange[1]) : yRange[1];
    annotations.push({
      x: ref.axis === "x" ? ref.value : xEdge,
      y: ref.axis === "y" ? ref.value : yEdge,
      text: ref.label!,
      showarrow: false,
      font: { size: 9, color: ref.color || "#505F79" },
      xanchor: ref.axis === "x" ? ("left" as const) : ("right" as const),
      yanchor: ref.axis === "y" ? ("bottom" as const) : ("top" as const),
      xshift: ref.axis === "x" ? 5 : 0,
      yshift: ref.axis === "y" ? 5 : 0,
    });
  }

  // Quadrant labels at corners with N=X counts
  const showQuadLabels = config.configurable?.show_quadrant_labels !== false;
  if (config.quadrant_labels && showQuadLabels) {
    const ql = config.quadrant_labels;
    const corners = [
      { key: "upper_right", px: 0.97, py: 0.97, xa: "right" as const, ya: "top" as const },
      { key: "upper_left", px: 0.03, py: 0.97, xa: "left" as const, ya: "top" as const },
      { key: "lower_right", px: 0.97, py: 0.03, xa: "right" as const, ya: "bottom" as const },
      { key: "lower_left", px: 0.03, py: 0.03, xa: "left" as const, ya: "bottom" as const },
    ];
    for (const c of corners) {
      if (ql[c.key]) {
        const count = quadrantCounts[c.key];
        const label = count != null ? `${ql[c.key]}\n(N=${count})` : ql[c.key];
        annotations.push({
          x: c.px, y: c.py,
          xref: "paper", yref: "paper",
          xanchor: c.xa, yanchor: c.ya,
          text: label,
          showarrow: false,
          font: {
            size: 12,
            color: c.key === "upper_right" ? "#BF2600" : "#505F79",
            family: "Open Sans, sans-serif",
          },
          opacity: 0.8,
          bgcolor: "rgba(255,255,255,0.7)",
          borderpad: 3,
        } as Partial<Plotly.Annotations>);
      }
    }
  }

  // ── Layout ──

  const logTickVals = [0.1, 0.2, 0.3, 0.5, 1, 2, 3, 5, 10, 20, 50];
  const logTickText = logTickVals.map((v) => String(v));

  const layout: Partial<Plotly.Layout> = {
    showlegend: traces.length > 1,
    legend: { orientation: "h", y: -0.18, x: 0.5, xanchor: "center" },
    xaxis: {
      title: { text: config.x_title || config.x_field },
      type: isLog ? "log" : undefined,
      tickvals: isLog ? logTickVals : undefined,
      ticktext: isLog ? logTickText : undefined,
      gridcolor: "#EBECF0",
      zeroline: false,
      range: xRange,
    },
    yaxis: {
      title: { text: config.y_title || config.y_field },
      type: isLog ? "log" : undefined,
      tickvals: isLog ? logTickVals : undefined,
      ticktext: isLog ? logTickText : undefined,
      gridcolor: "#EBECF0",
      zeroline: false,
      range: yRange,
    },
    margin: { l: 70, r: 20, t: 20, b: 70 },
    height: 500,
    plot_bgcolor: "#fff",
    paper_bgcolor: "#fff",
    font: { family: "Open Sans, sans-serif", color: "#091E42" },
    shapes,
    annotations,
    hovermode: "closest",
  };

  return (
    <div className="chart-container">
      <div className="chart-container__header">
        <h3 className="chart-container__title">{config.title}</h3>
      </div>
      <Plot
        data={traces}
        layout={layout}
        config={{ displayModeBar: false, responsive: true }}
        style={{ width: "100%" }}
      />
      {config.configurable?.footnote && (
        <div style={{ fontSize: 11, color: "#6B778C", padding: "4px 8px", fontStyle: "italic" }}>
          {config.configurable.footnote}
        </div>
      )}
    </div>
  );
}
