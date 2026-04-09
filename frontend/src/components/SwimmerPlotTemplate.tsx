import { useMemo } from "react";
import Plot from "react-plotly.js";

// ── Config interfaces (match swimmer_plot_v1.json schema) ──

interface LaneConfig {
  data_types: string[];
  category_field: string;
  color_map: Record<string, string>;
  default_color: string;
}

interface MarkerConfig {
  data_type: string;
  label: string;
  symbol: string;
  color: string;
  size: number;
  tooltip_fields: string[];
  tooltip_template?: string;
}

interface StatusEntry {
  symbol: string;
  color: string;
}

interface StatusConfig {
  field: string;
  entries: Record<string, StatusEntry>;
  default_symbol: string;
  default_color: string;
  gap_fraction: number;
  gap_min: number;
}

interface SwimmerConfigurable {
  sort_by?: string;
  sort_categories?: string[] | null;
  bar_thickness?: number;
  show_status_markers?: boolean;
  show_legend?: boolean;
  x_title?: string;
  max_visible?: number | null;
  footnote?: string | null;
}

export interface SwimmerConfig {
  type: string;
  title: string;
  field_map: Record<string, string>;
  lanes: LaneConfig;
  markers: MarkerConfig[];
  status: StatusConfig;
  configurable: SwimmerConfigurable;
}

interface SwimmerPlotTemplateProps {
  rows: Record<string, unknown>[];
  config: SwimmerConfig;
}

// ── Data model (generic — no domain knowledge) ──

interface LaneSegment {
  start: number;
  end: number;
  category: string;
}

interface MarkerEvent {
  time: number;
  markerType: string;
  fields: Record<string, unknown>;
}

interface SubjectData {
  id: string;
  arm: string;
  status: string;
  sortCategory: string;
  segments: LaneSegment[];
  events: MarkerEvent[];
  maxTime: number;
}

// ── Utilities ──

const AUTO_COLORS = [
  "#0052CC", "#00875A", "#FF991F", "#DE350B", "#6554C0",
  "#00B8D9", "#FF5630", "#36B37E", "#FFAB00", "#403294",
];

function resolveTooltip(
  template: string | undefined,
  fields: Record<string, unknown>,
  tooltipFields: string[],
): string {
  if (template) {
    return template.replace(/\{(\w+)\}/g, (_, key) => {
      const val = fields[key];
      return val != null ? String(val) : "";
    });
  }
  // Fallback: join tooltip_fields as "field: value"
  return tooltipFields
    .filter((f) => fields[f] != null && String(fields[f]) !== "")
    .map((f) => `${f}: ${fields[f]}`)
    .join("<br>");
}

// ── Data processing ──

function processData(
  rows: Record<string, unknown>[],
  config: SwimmerConfig,
): SubjectData[] {
  const f = config.field_map;
  const laneTypes = new Set(config.lanes.data_types);
  const subjects = new Map<string, SubjectData>();

  for (const row of rows) {
    const dataType = String(row[f.data_type] || "");
    const subj = String(row[f.subject] || "");
    if (!subj) continue;

    if (!subjects.has(subj)) {
      subjects.set(subj, {
        id: subj,
        arm: "",
        status: "",
        sortCategory: "",
        segments: [],
        events: [],
        maxTime: 0,
      });
    }
    const s = subjects.get(subj)!;
    const time = Number(row[f.time]) || 0;
    if (time > s.maxTime) s.maxTime = time;

    // Update subject-level fields from rows that carry them
    if (row[f.arm]) s.arm = String(row[f.arm]);
    if (row[f.status]) s.status = String(row[f.status]);
    if (f.sort_category && row[f.sort_category]) {
      s.sortCategory = String(row[f.sort_category]);
    }

    if (laneTypes.has(dataType)) {
      const category = String(row[config.lanes.category_field] || "");
      s.segments.push({ start: time, end: time, category });
    } else if (dataType) {
      s.events.push({ time, markerType: dataType, fields: { ...row } });
    }
  }

  // Compute segment end days (each runs until the next assessment)
  for (const s of subjects.values()) {
    s.segments.sort((a, b) => a.start - b.start);
    for (let i = 0; i < s.segments.length; i++) {
      s.segments[i].end =
        i < s.segments.length - 1 ? s.segments[i + 1].start : s.maxTime;
    }
  }

  return sortSubjects([...subjects.values()], config.configurable);
}

function sortSubjects(
  subjects: SubjectData[],
  cfg: SwimmerConfigurable,
): SubjectData[] {
  const sortBy = cfg.sort_by || "duration_desc";

  if (sortBy === "duration_asc") {
    return subjects.sort((a, b) => a.maxTime - b.maxTime);
  }
  if (sortBy === "arm") {
    return subjects.sort((a, b) => {
      const cmp = a.arm.localeCompare(b.arm);
      return cmp !== 0 ? cmp : b.maxTime - a.maxTime;
    });
  }
  if (sortBy === "alpha") {
    return subjects.sort((a, b) => a.id.localeCompare(b.id));
  }
  if (sortBy === "category" && cfg.sort_categories) {
    const order = cfg.sort_categories;
    return subjects.sort((a, b) => {
      const ai = order.indexOf(a.sortCategory);
      const bi = order.indexOf(b.sortCategory);
      const aIdx = ai === -1 ? order.length : ai;
      const bIdx = bi === -1 ? order.length : bi;
      if (aIdx !== bIdx) return aIdx - bIdx;
      return b.maxTime - a.maxTime;
    });
  }
  // Default: duration_desc
  return subjects.sort((a, b) => b.maxTime - a.maxTime);
}

// ── Component ──

export default function SwimmerPlotTemplate({ rows, config }: SwimmerPlotTemplateProps) {
  const cfg = config.configurable || {};

  const subjects = useMemo(
    () => {
      let result = processData(rows, config);
      if (cfg.max_visible && cfg.max_visible > 0) {
        result = result.slice(0, cfg.max_visible);
      }
      return result;
    },
    [rows, config, cfg.max_visible],
  );

  const { traces, legendItems } = useMemo(() => {
    const allTraces: Plotly.Data[] = [];
    const legend: { label: string; color: string; symbol: string }[] = [];
    const barThickness = cfg.bar_thickness || 0.7;

    // ── 1. Lane traces — one per category ──
    const categories = [
      ...new Set(subjects.flatMap((s) => s.segments.map((seg) => seg.category))),
    ];
    for (const cat of categories) {
      const xStarts: number[] = [];
      const xWidths: number[] = [];
      const yLabels: string[] = [];
      const hoverTexts: string[] = [];

      for (const s of subjects) {
        for (const seg of s.segments) {
          if (seg.category !== cat) continue;
          const width = Math.max(seg.end - seg.start, 1);
          xStarts.push(seg.start);
          xWidths.push(width);
          yLabels.push(s.id);
          hoverTexts.push(
            `${s.id}<br>Response: ${cat}<br>Day ${seg.start}–${seg.end}<br>Arm: ${s.arm}`,
          );
        }
      }

      if (xStarts.length > 0) {
        const color =
          config.lanes.color_map[cat] || config.lanes.default_color || AUTO_COLORS[categories.indexOf(cat) % AUTO_COLORS.length];
        allTraces.push({
          type: "bar",
          orientation: "h",
          x: xWidths,
          y: yLabels,
          base: xStarts,
          name: cat,
          marker: { color },
          width: barThickness,
          hovertext: hoverTexts,
          hoverinfo: "text",
          showlegend: false,
        } as Plotly.Data);
        legend.push({ label: cat, color, symbol: "bar" });
      }
    }

    // ── 2. Marker traces — one per config.markers[] entry ──
    for (const mc of config.markers) {
      const mX: number[] = [];
      const mY: string[] = [];
      const mHover: string[] = [];

      for (const s of subjects) {
        for (const ev of s.events) {
          if (ev.markerType !== mc.data_type) continue;
          mX.push(ev.time);
          mY.push(s.id);
          mHover.push(resolveTooltip(mc.tooltip_template, ev.fields, mc.tooltip_fields));
        }
      }

      if (mX.length > 0) {
        allTraces.push({
          type: "scatter",
          mode: "markers",
          x: mX,
          y: mY,
          name: mc.label,
          marker: {
            symbol: mc.symbol,
            size: mc.size,
            color: mc.color,
            line: { color: "#fff", width: 1 },
          },
          hovertext: mHover,
          hoverinfo: "text",
          showlegend: false,
        } as Plotly.Data);
        legend.push({ label: mc.label, color: mc.color, symbol: mc.symbol });
      }
    }

    // ── 3. Status traces — one per status value ──
    if (cfg.show_status_markers !== false) {
      const maxDay = Math.max(...subjects.map((s) => s.maxTime), 0);
      const gapFrac = config.status?.gap_fraction ?? 0.05;
      const gapMin = config.status?.gap_min ?? 10;
      const statusGap = Math.max(maxDay * gapFrac, gapMin);

      const statusTypes = [...new Set(subjects.map((s) => s.status).filter(Boolean))];

      for (const st of statusTypes) {
        const sX: number[] = [];
        const sY: string[] = [];
        const sHover: string[] = [];

        for (const s of subjects) {
          if (s.status !== st) continue;
          sX.push(s.maxTime + statusGap);
          sY.push(s.id);
          sHover.push(`${s.id}<br>Status: ${st}<br>BOR: ${s.sortCategory}`);
        }

        if (sX.length > 0) {
          const entry = config.status.entries[st];
          const symbol = entry?.symbol || config.status.default_symbol || "circle";
          const color = entry?.color || config.status.default_color || "#97A0AF";

          allTraces.push({
            type: "scatter",
            mode: "markers",
            x: sX,
            y: sY,
            name: st,
            marker: {
              symbol,
              size: 11,
              color,
              line: { color: "#fff", width: 1.5 },
            },
            hovertext: sHover,
            hoverinfo: "text",
            showlegend: false,
          } as Plotly.Data);
          legend.push({ label: st, color, symbol });
        }
      }
    }

    return { traces: allTraces, legendItems: legend };
  }, [subjects, config, cfg]);

  if (subjects.length === 0) {
    return <div className="empty-state">No data available for swimmer plot.</div>;
  }

  // ── Layout ──

  const subjectIds = subjects.map((s) => s.id);
  const plotHeight = Math.max(300, subjects.length * 20 + 80);

  const layout: Partial<Plotly.Layout> = {
    barmode: "overlay",
    bargap: 0.15,
    xaxis: {
      title: { text: cfg.x_title || "Study Day" },
      zeroline: false,
      gridcolor: "#EBECF0",
      side: "top" as const,
    },
    yaxis: {
      type: "category" as const,
      autotypenumbers: "strict",
      categoryorder: "array",
      categoryarray: [...subjectIds].reverse(),
      automargin: true,
      tickfont: { size: 9 },
      range: [-0.5, subjectIds.length - 0.5],
    },
    showlegend: false,
    margin: { l: 80, r: 30, t: 30, b: 40 },
    height: plotHeight,
    plot_bgcolor: "#fff",
    paper_bgcolor: "#fff",
    font: { family: "Open Sans, sans-serif", color: "#091E42" },
    hovermode: "closest",
  };

  // ── Legend symbol renderer ──

  const symbolSvg = (sym: string, color: string) => {
    if (sym === "bar")
      return <span style={{ display: "inline-block", width: 16, height: 10, background: color, borderRadius: 2 }} />;
    if (sym === "circle")
      return <span style={{ display: "inline-block", width: 10, height: 10, borderRadius: "50%", background: color }} />;
    if (sym === "triangle-down" || sym === "triangle-up")
      return (
        <span
          style={{
            display: "inline-block", width: 0, height: 0,
            borderLeft: "6px solid transparent", borderRight: "6px solid transparent",
            ...(sym === "triangle-down"
              ? { borderTop: `10px solid ${color}` }
              : { borderBottom: `10px solid ${color}` }),
          }}
        />
      );
    if (sym === "triangle-right")
      return (
        <span
          style={{
            display: "inline-block", width: 0, height: 0,
            borderTop: "6px solid transparent", borderBottom: "6px solid transparent",
            borderLeft: `10px solid ${color}`,
          }}
        />
      );
    if (sym === "x")
      return <span style={{ fontWeight: 700, color, fontSize: 14, lineHeight: "10px" }}>✕</span>;
    if (sym === "diamond")
      return <span style={{ display: "inline-block", width: 10, height: 10, background: color, transform: "rotate(45deg)", borderRadius: 1 }} />;
    if (sym === "square")
      return <span style={{ display: "inline-block", width: 10, height: 10, background: color, borderRadius: 1 }} />;
    // Default: circle
    return <span style={{ display: "inline-block", width: 10, height: 10, borderRadius: "50%", background: color }} />;
  };

  return (
    <div className="chart-container">
      <div className="chart-container__header">
        <h3 className="chart-container__title">{config.title}</h3>
      </div>

      {/* Fixed legend */}
      {cfg.show_legend !== false && (
        <div
          style={{
            display: "flex", flexWrap: "wrap", gap: "12px", padding: "8px 0",
            borderBottom: "1px solid #EBECF0", marginBottom: 8,
          }}
        >
          {legendItems.map((item) => (
            <div
              key={item.label}
              style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 11, color: "#505F79" }}
            >
              {symbolSvg(item.symbol, item.color)}
              <span>{item.label}</span>
            </div>
          ))}
        </div>
      )}

      {/* Scrollable chart */}
      <div style={{ overflowY: "auto", maxHeight: 550 }}>
        <Plot
          data={traces}
          layout={layout}
          config={{ displayModeBar: true, responsive: true }}
          style={{ width: "100%" }}
        />
      </div>

      {cfg.footnote && (
        <div style={{ fontSize: 11, color: "#6B778C", padding: "4px 8px", fontStyle: "italic" }}>
          {cfg.footnote}
        </div>
      )}
    </div>
  );
}
