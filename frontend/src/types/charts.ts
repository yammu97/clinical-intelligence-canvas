/**
 * Discriminated union for all chart configurations.
 *
 * Each chart type has its own config interface (defined in its template file).
 * This union ensures TypeScript narrows the type when you check `config.type`,
 * eliminating `as any` casts and giving exhaustiveness checking.
 *
 * To add a new chart type:
 *   1. Define its config interface in the new template file
 *   2. Add it to ChartType and ChartConfig below
 *   3. Add the case in MessageBubble's renderChart switch
 *   4. TypeScript will error if you miss a case
 */

import type { VisualConfig } from "../components/BarChartTemplate";
import type { SwimmerConfig } from "../components/SwimmerPlotTemplate";
import type { ScatterConfig } from "../components/ScatterTemplate";
import type { WaterfallConfig } from "../components/WaterfallTemplate";
import type { HeatmapConfig } from "../components/HeatmapTemplate";
import type { KpiConfig } from "../components/KpiCardTemplate";

// Bar subtypes share VisualConfig
export type BarType = "stacked_bar" | "grouped_bar" | "horizontal_bar" | "vertical_bar" | "bar";

export type ChartType = BarType | "line" | "swimmer" | "kpi" | "waterfall" | "scatter" | "heatmap";

// Discriminated union — TypeScript narrows on `type` field
export type ChartConfig =
  | (VisualConfig & { type: BarType })
  | (VisualConfig & { type: "line" })
  | (SwimmerConfig & { type: "swimmer" })
  | (ScatterConfig & { type: "scatter" })
  | (WaterfallConfig & { type: "waterfall" })
  | (HeatmapConfig & { type: "heatmap" })
  | (KpiConfig & { type: "kpi" });

export type SavedChartConfig = ChartConfig & {
  _template_id?: string;
  _study_id?: string;
};

export type ChartConfigByType<T extends ChartType> = Extract<ChartConfig, { type: T }>;

export function isBarType(type: string): type is BarType {
  return ["stacked_bar", "grouped_bar", "horizontal_bar", "vertical_bar", "bar"].includes(type);
}

export function isChartType(type: string): type is ChartType {
  return isBarType(type) || ["line", "swimmer", "kpi", "waterfall", "scatter", "heatmap"].includes(type);
}

export function hasChartType<T extends ChartType>(
  config: ChartConfig,
  type: T,
): config is ChartConfigByType<T> {
  return config.type === type;
}
