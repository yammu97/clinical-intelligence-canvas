import { useMemo } from "react";
import Plot from "react-plotly.js";

export interface HeatmapConfig {
  type: string;
  title: string;
  x_field: string;
  y_field?: string;
  stack_field?: string;
  value_field?: string | null;
  color_scale?: string;
  suggestion?: string;
  insight?: string;
}

interface HeatmapTemplateProps {
  rows: Record<string, unknown>[];
  config: HeatmapConfig;
}

// Clinical color scales: low = light, high = dark
const COLOR_SCALES: Record<string, Array<[number, string]>> = {
  clinical: [[0, "#F4F8F9"], [0.25, "#B3D4FF"], [0.5, "#4C9AFF"], [0.75, "#0052CC"], [1, "#091E42"]],
  severity: [[0, "#F4F8F9"], [0.25, "#ABF5D1"], [0.5, "#FFE380"], [0.75, "#FF8B00"], [1, "#DE350B"]],
  default: [[0, "#F4F8F9"], [0.5, "#4C9AFF"], [1, "#0052CC"]],
};

export default function HeatmapTemplate({ rows, config }: HeatmapTemplateProps) {
  const { z, xLabels, yLabels, truncatedRows } = useMemo(() => {
    // y_field or stack_field — either works as the second dimension
    const yKey = config.y_field || config.stack_field || "";
    if (!yKey) {
      return { z: [], xLabels: [], yLabels: [], truncatedRows: 0 };
    }

    // Collect unique x and y values
    const xSet = new Set<string>();
    const ySet = new Set<string>();
    const counts = new Map<string, number>();

    for (const row of rows) {
      const xVal = String(row[config.x_field] || "");
      const yVal = String(row[yKey] || "");
      if (!xVal || !yVal) continue;

      xSet.add(xVal);
      ySet.add(yVal);

      const key = `${yVal}|||${xVal}`;
      if (config.value_field && row[config.value_field] != null) {
        counts.set(key, (counts.get(key) || 0) + Number(row[config.value_field]));
      } else {
        counts.set(key, (counts.get(key) || 0) + 1);
      }
    }

    // Sort: x alphabetically, y by total count descending
    const xArr = [...xSet].sort();
    const yArrFull = [...ySet].sort((a, b) => {
      const totalA = xArr.reduce((sum, x) => sum + (counts.get(`${a}|||${x}`) || 0), 0);
      const totalB = xArr.reduce((sum, x) => sum + (counts.get(`${b}|||${x}`) || 0), 0);
      return totalB - totalA;
    });

    // Limit to top 30 rows by frequency to prevent browser crash on large datasets
    const MAX_ROWS = 30;
    const yArr = yArrFull.slice(0, MAX_ROWS);
    const wasTruncated = yArrFull.length > MAX_ROWS;

    // Build z matrix (rows = y, columns = x)
    const matrix: number[][] = yArr.map((yVal) =>
      xArr.map((xVal) => counts.get(`${yVal}|||${xVal}`) || 0),
    );

    return { z: matrix, xLabels: xArr, yLabels: yArr, truncatedRows: wasTruncated ? yArrFull.length : 0 };
  }, [rows, config]);

  if (z.length === 0 || xLabels.length === 0) {
    return <div className="empty-state">Insufficient data for heatmap.</div>;
  }

  // Cell value annotations — skip when matrix is too large (>200 cells)
  const annotations: Partial<Plotly.Annotations>[] = [];
  const cellCount = yLabels.length * xLabels.length;
  const maxVal = Math.max(...z.flat());
  if (cellCount <= 200) {
    for (let yi = 0; yi < yLabels.length; yi++) {
      for (let xi = 0; xi < xLabels.length; xi++) {
        const val = z[yi][xi];
        if (val > 0) {
          annotations.push({
            x: xLabels[xi],
            y: yLabels[yi],
            text: String(val),
            showarrow: false,
            font: {
              size: 10,
              color: val > maxVal * 0.6 ? "#FFFFFF" : "#172B4D",
            },
          });
        }
      }
    }
  }

  const scaleName = config.color_scale || "default";
  const colorscale = COLOR_SCALES[scaleName] || COLOR_SCALES.default;

  // Dynamic height: 40px per row, min 300, max 600
  const plotHeight = Math.min(600, Math.max(300, yLabels.length * 40 + 100));
  // Dynamic left margin for long y-axis labels
  const maxLabelLen = Math.max(...yLabels.map((l) => l.length));
  const leftMargin = Math.min(250, Math.max(80, maxLabelLen * 6.5));

  const layout: Partial<Plotly.Layout> = {
    showlegend: false,
    xaxis: {
      side: "top",
      tickangle: xLabels.some((l) => l.length > 8) ? -45 : 0,
      tickfont: { size: 10 },
      gridcolor: "#EBECF0",
    },
    yaxis: {
      autorange: "reversed",
      tickfont: { size: 10 },
      gridcolor: "#EBECF0",
    },
    margin: { l: leftMargin, r: 20, t: 60, b: 20 },
    height: plotHeight,
    plot_bgcolor: "#fff",
    paper_bgcolor: "#fff",
    font: { family: "Open Sans, sans-serif", color: "#091E42" },
    annotations,
  };

  const trace: Plotly.Data = {
    type: "heatmap",
    z,
    x: xLabels,
    y: yLabels,
    colorscale,
    showscale: true,
    colorbar: {
      thickness: 15,
      tickfont: { size: 10 },
      title: { text: config.value_field || "Count", font: { size: 10 } },
    },
    hovertemplate: "%{y}<br>%{x}<br>Value: %{z}<extra></extra>",
  } as Plotly.Data;

  return (
    <div className="chart-container">
      <div className="chart-container__header">
        <h3 className="chart-container__title">{config.title}</h3>
      </div>
      <Plot
        data={[trace]}
        layout={layout}
        config={{ displayModeBar: false, responsive: true }}
        style={{ width: "100%" }}
      />
      {truncatedRows && truncatedRows > 0 && (
        <div style={{ fontSize: 11, color: "#6B778C", padding: "4px 8px", fontStyle: "italic" }}>
          Showing top 30 of {truncatedRows} categories by frequency.
        </div>
      )}
    </div>
  );
}
