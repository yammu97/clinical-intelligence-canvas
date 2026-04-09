import { useState, useCallback, memo } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { sendFeedback } from "../api/client";
import BarChartTemplate, { BAR_TYPES } from "./BarChartTemplate";
import LineChartTemplate from "./LineChartTemplate";
import ChartTypeSwitcher from "./ChartTypeSwitcher";
import SwimmerPlotTemplate from "./SwimmerPlotTemplate";
import KpiCardTemplate from "./KpiCardTemplate";
import WaterfallTemplate from "./WaterfallTemplate";
import ScatterTemplate from "./ScatterTemplate";
import HeatmapTemplate from "./HeatmapTemplate";
import InsightCard from "./InsightCard";
import PinToDashboard from "./PinToDashboard";
import { hasChartType, isBarType, type ChartConfig } from "../types/charts";
import "../styles/clinical.css";

const SUPPORTED_TYPES = new Set([...BAR_TYPES, "line", "swimmer", "kpi", "waterfall", "scatter", "heatmap"]);

interface MessageBubbleProps {
  role: "user" | "assistant";
  text: string;
  sql?: string | null;
  phiWarning?: string[] | null;
  executedResults?: Record<string, unknown>[] | null;
  truncated?: boolean;
  totalCount?: number | null;
  visualConfig?: ChartConfig | null;
  awaitingConfirmation?: boolean;
  onConfirm?: () => void;
  onReject?: () => void;
  logId?: string | null;
  executionMode?: string | null;
  transparencyCopy?: string | null;
  nextActions?: string[] | null;
  onDrillDown?: (action: string) => void;
}

function MessageBubble({
  role,
  text,
  sql,
  phiWarning,
  executedResults,
  truncated,
  totalCount,
  visualConfig,
  awaitingConfirmation,
  onConfirm,
  onReject,
  logId,
  executionMode,
  transparencyCopy,
  nextActions,
  onDrillDown,
}: MessageBubbleProps) {
  const [sqlOpen, setSqlOpen] = useState(false);
  // Auto-show chart for refinements (no SQL) and template renders (__template__: marker)
  const isAutoShow = !!(visualConfig && executedResults && (!sql || sql?.startsWith("__template__:")));
  const [viewMode, setViewMode] = useState<"pending" | "chart" | "table">(
    isAutoShow ? "chart" : visualConfig ? "pending" : "table"
  );
  const [activeChartType, setActiveChartType] = useState<string | null>(
    visualConfig?.type ?? null
  );
  const hasResults = executedResults && executedResults.length > 0;
  const [feedbackGiven, setFeedbackGiven] = useState<"up" | "down" | null>(null);

  const handleFeedback = useCallback((rating: "up" | "down") => {
    if (!logId || feedbackGiven) return;
    setFeedbackGiven(rating);
    sendFeedback(logId, rating).catch(() => {});
  }, [logId, feedbackGiven]);

  const renderTable = () => (
    <div className="results-block">
      <div className="results-header">
        Results — {truncated && totalCount
          ? `Showing ${executedResults!.length.toLocaleString()} of ${totalCount.toLocaleString()} rows`
          : truncated
          ? `${executedResults!.length.toLocaleString()}+ rows (truncated)`
          : `${executedResults!.length} rows`}
      </div>
      <div className="results-table-wrapper">
        <table className="results-table">
          <thead>
            <tr>
              {Object.keys(executedResults![0]).map((col) => (
                <th key={col}>{col}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {executedResults!.slice(0, 50).map((row, i) => (
              <tr key={i}>
                {Object.values(row).map((val, j) => (
                  <td key={j}>{val == null ? "NULL" : String(val)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {executedResults!.length > 50 && (
        <div className="results-note">
          Showing first 50 of {executedResults!.length} rows
        </div>
      )}
    </div>
  );

  const renderChart = () => {
    if (!visualConfig || !hasResults || !activeChartType) return null;

    const rows = executedResults!;
    const config = { ...visualConfig, type: activeChartType } as ChartConfig;
    const pin = sql ? <PinToDashboard config={config} sql={sql} /> : null;

    if (isBarType(activeChartType) && hasChartType(config, activeChartType)) {
      return <BarChartTemplate rows={rows} config={config} sql={sql} suggestedType={visualConfig.type} />;
    }

    switch (activeChartType) {
      case "line":
        return hasChartType(config, "line")
          ? <LineChartTemplate rows={rows} config={config} sql={sql} suggestedType={visualConfig.type} />
          : null;
      case "swimmer":
        return hasChartType(config, "swimmer")
          ? <><SwimmerPlotTemplate rows={rows} config={config} />{pin}</>
          : null;
      case "scatter":
        return hasChartType(config, "scatter")
          ? <><ScatterTemplate rows={rows} config={config} />{pin}</>
          : null;
      case "waterfall":
        return hasChartType(config, "waterfall")
          ? <><WaterfallTemplate rows={rows} config={config} />{pin}</>
          : null;
      case "heatmap":
        return hasChartType(config, "heatmap")
          ? <><HeatmapTemplate rows={rows} config={config} />{pin}</>
          : null;
      case "kpi":
        return hasChartType(config, "kpi")
          ? <><KpiCardTemplate rows={rows} config={config} />{pin}</>
          : null;
      default:
        return (
          <div className="chart-unavailable" style={{
            padding: "16px", background: "#FFFAE6", border: "1px solid #FFE380",
            borderRadius: "6px", fontSize: "13px", color: "#172B4D",
          }}>
            Chart type &ldquo;{activeChartType}&rdquo; is not yet supported. Data is shown in the table below.
          </div>
        );
    }
  };

  return (
    <div className={`message-bubble ${role}`}>
      <div className="message-role">{role === "user" ? "You" : "Assistant"}</div>

      {hasResults ? (
        <>
          {/* Transparency copy for auto-summary */}
          {transparencyCopy && executionMode === "auto_summary" && (
            <div className="transparency-copy" style={{
              fontSize: "12px", color: "#6B778C", fontStyle: "italic",
              marginBottom: 4, padding: "4px 0",
            }}>{transparencyCopy}</div>
          )}

          {/* Always show text answer first */}
          {typeof text === "string" && text.trim() && (
            <div className="message-text"><ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown></div>
          )}

          {/* Visualize button — only if LLM suggested a visual and chart not yet shown */}
          {visualConfig && viewMode === "pending" && (
            <button
              className="visualize-btn"
              onClick={() => {
                setActiveChartType(visualConfig.type);
                setViewMode("chart");
              }}
            >
              Visualize
            </button>
          )}

          {/* Chart with type switcher */}
          {viewMode === "chart" && activeChartType && (
            <>
              <div className="view-toggle">
                {!["kpi", "swimmer", "waterfall", "scatter", "heatmap"].includes(activeChartType) && (
                <ChartTypeSwitcher
                  activeType={activeChartType}
                  onChange={(chartType) => setActiveChartType(chartType)}
                />
                )}
                <button className="view-toggle__btn" onClick={() => setViewMode("table")}>Table</button>
              </div>
              {renderChart()}
              {activeChartType && !SUPPORTED_TYPES.has(activeChartType) && renderTable()}
              {visualConfig && "insight" in visualConfig && visualConfig.insight && (
                <InsightCard insight={visualConfig.insight} />
              )}
            </>
          )}

          {/* Table view */}
          {(viewMode === "table" || (!visualConfig && viewMode === "pending")) && (
            <>
              {visualConfig && viewMode === "table" && (
                <button className="view-toggle__btn" onClick={() => setViewMode("chart")} style={{ marginBottom: 8 }}>Chart</button>
              )}
              {renderTable()}
            </>
          )}

          {/* Drill-down actions — separate from chart/table toggle */}
          {nextActions && nextActions.length > 0 && onDrillDown && (
            <div className="drilldown-actions" style={{ display: "flex", gap: 8, marginTop: 10, flexWrap: "wrap" }}>
              {nextActions.map((action) => (
                <button
                  key={action}
                  onClick={() => onDrillDown(action)}
                  style={{
                    background: "#F4F5F7", border: "1px solid #DFE1E6",
                    borderRadius: 4, padding: "4px 12px", fontSize: 13,
                    cursor: "pointer", color: "#172B4D",
                  }}
                >{action}</button>
              ))}
            </div>
          )}
        </>
      ) : (
        <>
          <div className="message-text"><ReactMarkdown remarkPlugins={[remarkGfm]}>{text.trim()}</ReactMarkdown></div>

          {phiWarning && phiWarning.length > 0 && (
            <span className="phi-bubble" data-tip={`Protected columns: ${phiWarning.join(", ")}`}>
              &#x1F6C8;
            </span>
          )}

          {sql && (
            <div className="sql-block">
              <div
                className={`sql-header sql-toggle${sqlOpen ? " open" : ""}`}
                onClick={() => setSqlOpen(!sqlOpen)}
              >
                {sqlOpen ? "Hide SQL" : "Show SQL"}
              </div>
              {sqlOpen && <pre><code>{sql}</code></pre>}
            </div>
          )}

          {awaitingConfirmation && onConfirm && (
            <div className="confirm-inline">
              <button className="confirm-yes" onClick={onConfirm}>Run query</button>
              <button className="confirm-no" onClick={onReject}>Adjust</button>
            </div>
          )}
        </>
      )}

      {role === "assistant" && logId && (
        <div style={{ display: "flex", gap: 6, marginTop: 8, opacity: feedbackGiven ? 0.5 : 1 }}>
          <button
            onClick={() => handleFeedback("up")}
            disabled={!!feedbackGiven}
            style={{
              background: feedbackGiven === "up" ? "#E3FCEF" : "transparent",
              border: "1px solid #DFE1E6", borderRadius: 4, padding: "2px 8px",
              cursor: feedbackGiven ? "default" : "pointer", fontSize: 14,
            }}
            title="Helpful"
          >
            {feedbackGiven === "up" ? "Helpful" : "\u{1F44D}"}
          </button>
          <button
            onClick={() => handleFeedback("down")}
            disabled={!!feedbackGiven}
            style={{
              background: feedbackGiven === "down" ? "#FFEBE6" : "transparent",
              border: "1px solid #DFE1E6", borderRadius: 4, padding: "2px 8px",
              cursor: feedbackGiven ? "default" : "pointer", fontSize: 14,
            }}
            title="Not helpful"
          >
            {feedbackGiven === "down" ? "Not helpful" : "\u{1F44E}"}
          </button>
        </div>
      )}
    </div>
  );
}

export default memo(MessageBubble);
