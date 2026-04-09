import { useState, useEffect } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { getDashboard, refreshTab, renderTemplate, getStudies } from "../api/client";
import BarChartTemplate from "../components/BarChartTemplate";
import LineChartTemplate from "../components/LineChartTemplate";
import SwimmerPlotTemplate from "../components/SwimmerPlotTemplate";
import KpiCardTemplate from "../components/KpiCardTemplate";
import WaterfallTemplate from "../components/WaterfallTemplate";
import ScatterTemplate from "../components/ScatterTemplate";
import HeatmapTemplate from "../components/HeatmapTemplate";
import InsightCard from "../components/InsightCard";
import { hasChartType, isBarType, type SavedChartConfig } from "../types/charts";
import "../styles/clinical.css";

interface Tab {
  id: string;
  name: string;
  sql: string;
  visual_config: SavedChartConfig;
}

interface TabData {
  rows: Record<string, unknown>[];
  truncated: boolean;
  loading: boolean;
  error: string | null;
}

export default function DashboardViewPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const [dashboardName, setDashboardName] = useState("");
  const [tabs, setTabs] = useState<Tab[]>([]);
  const [activeTab, setActiveTab] = useState<string | null>(null);
  const [tabData, setTabData] = useState<Record<string, TabData>>({});
  const [loading, setLoading] = useState(true);

  // Study selector
  const [studies, setStudies] = useState<string[]>([]);
  const [studyId, setStudyId] = useState("");

  // Load studies
  useEffect(() => {
    getStudies(import.meta.env.VITE_DEFAULT_ACCOUNT || "demo_account").then((s) => {
      setStudies(s);
      if (s.length > 0) setStudyId(s[0]);
    }).catch(() => setStudies([]));
  }, []);

  // Load dashboard metadata
  useEffect(() => {
    if (!id) return;
    getDashboard(id)
      .then((d) => {
        setDashboardName(d.name);
        setTabs(d.tabs);
        if (d.tabs.length > 0) {
          setActiveTab(d.tabs[0].id);
          // Use the first template tab's study_id as default if available
          const firstTemplate = d.tabs.find((t) => t.sql.startsWith("__template__:"));
          if (firstTemplate?.visual_config?._study_id) {
            setStudyId(firstTemplate.visual_config._study_id);
          }
        }
      })
      .catch(() => navigate("/dashboards"))
      .finally(() => setLoading(false));
  }, [id, navigate]);

  // Load data for active tab when tab or study changes
  useEffect(() => {
    if (!id || !activeTab || !studyId) return;

    const cacheKey = `${activeTab}__${studyId}`;
    if (tabData[cacheKey]?.rows) return;

    setTabData((prev) => ({
      ...prev,
      [cacheKey]: { rows: [], truncated: false, loading: true, error: null },
    }));

    const tab = tabs.find((t) => t.id === activeTab);
    if (!tab) return;

    // Template-based tab: call template render endpoint
    if (tab.sql.startsWith("__template__:")) {
      const templateId = tab.sql.replace("__template__:", "");
      renderTemplate(templateId, studyId)
        .then((result) => {
          setTabData((prev) => ({
            ...prev,
            [cacheKey]: { rows: result.rows, truncated: result.truncated, loading: false, error: null },
          }));
        })
        .catch((err) => {
          setTabData((prev) => ({
            ...prev,
            [cacheKey]: { rows: [], truncated: false, loading: false, error: err.message },
          }));
        });
    } else {
      // Chat-generated tab: use refresh endpoint
      refreshTab(id, activeTab, studyId)
        .then((result) => {
          setTabData((prev) => ({
            ...prev,
            [cacheKey]: { rows: result.rows, truncated: result.truncated, loading: false, error: null },
          }));
        })
        .catch((err) => {
          setTabData((prev) => ({
            ...prev,
            [cacheKey]: { rows: [], truncated: false, loading: false, error: err.message },
          }));
        });
    }
  }, [id, activeTab, studyId, tabs, tabData]);

  if (loading) {
    return <div className="page"><div className="empty-state">Loading...</div></div>;
  }

  const activeTabObj = tabs.find((t) => t.id === activeTab);
  const cacheKey = activeTab ? `${activeTab}__${studyId}` : null;
  const activeData = cacheKey ? tabData[cacheKey] : null;

  return (
    <div className="page">
      <div className="dashboard-view__header">
        <button className="dashboard-view__back" onClick={() => navigate("/dashboards")}>
          Dashboards
        </button>
        <span className="dashboard-view__separator">/</span>
        <h1>{dashboardName}</h1>

        {studies.length > 0 && (
          <div style={{ marginLeft: "auto" }}>
            <select
              value={studyId}
              onChange={(e) => { setStudyId(e.target.value); setTabData({}); }}
              style={{ padding: "6px 12px", fontSize: "13px", borderRadius: "6px", border: "1px solid #EBECF0" }}
            >
              {studies.map((s) => (
                <option key={s} value={s}>{s}</option>
              ))}
            </select>
          </div>
        )}
      </div>

      {tabs.length === 0 && (
        <div className="empty-state">This dashboard has no visuals yet.</div>
      )}

      {tabs.length > 0 && (
        <>
          <div className="dashboard-tabs">
            {tabs.map((tab) => (
              <button
                key={tab.id}
                className={`dashboard-tab ${tab.id === activeTab ? "dashboard-tab--active" : ""}`}
                onClick={() => setActiveTab(tab.id)}
              >
                {tab.name}
              </button>
            ))}
          </div>

          <div className="dashboard-tab-content">
            {activeData?.loading && (
              <div className="empty-state">Loading data for {studyId}...</div>
            )}
            {activeData?.error && (
              <div className="error-banner">{activeData.error}</div>
            )}
            {activeData?.rows && activeData.rows.length > 0 && activeTabObj && (
              <>
                {isBarType(activeTabObj.visual_config.type) && hasChartType(activeTabObj.visual_config, activeTabObj.visual_config.type) && (
                  <BarChartTemplate
                    rows={activeData.rows}
                    config={activeTabObj.visual_config}
                    sql={activeTabObj.sql}
                  />
                )}
                {hasChartType(activeTabObj.visual_config, "line") && (
                  <LineChartTemplate
                    rows={activeData.rows}
                    config={activeTabObj.visual_config}
                    sql={activeTabObj.sql}
                  />
                )}
                {hasChartType(activeTabObj.visual_config, "swimmer") && (
                  <SwimmerPlotTemplate
                    rows={activeData.rows}
                    config={activeTabObj.visual_config}
                  />
                )}
                {hasChartType(activeTabObj.visual_config, "kpi") && (
                  <KpiCardTemplate
                    rows={activeData.rows}
                    config={activeTabObj.visual_config}
                  />
                )}
                {hasChartType(activeTabObj.visual_config, "waterfall") && (
                  <WaterfallTemplate
                    rows={activeData.rows}
                    config={activeTabObj.visual_config}
                  />
                )}
                {hasChartType(activeTabObj.visual_config, "scatter") && (
                  <ScatterTemplate
                    rows={activeData.rows}
                    config={activeTabObj.visual_config}
                  />
                )}
                {hasChartType(activeTabObj.visual_config, "heatmap") && (
                  <HeatmapTemplate
                    rows={activeData.rows}
                    config={activeTabObj.visual_config}
                  />
                )}
                {"insight" in activeTabObj.visual_config && activeTabObj.visual_config.insight && (
                  <InsightCard insight={activeTabObj.visual_config.insight} />
                )}
              </>
            )}
          </div>
        </>
      )}
    </div>
  );
}
