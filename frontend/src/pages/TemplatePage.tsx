import { useState, useEffect } from "react";
import {
  listTemplates,
  renderTemplate,
  getStudies,
  listDashboards,
  createDashboard,
  addTabToDashboard,
  type TemplateSummary,
  type DashboardSummary,
} from "../api/client";
import SwimmerPlotTemplate from "../components/SwimmerPlotTemplate";
import { hasChartType, type SavedChartConfig } from "../types/charts";
import "../styles/clinical.css";

export default function TemplatePage() {
  const [templates, setTemplates] = useState<TemplateSummary[]>([]);
  const [studies, setStudies] = useState<string[]>([]);
  const [studyId, setStudyId] = useState("");
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<{
    templateId: string;
    template: SavedChartConfig;
    rows: Record<string, unknown>[];
  } | null>(null);
  const [error, setError] = useState("");

  // Pin to dashboard state
  const [dashboards, setDashboards] = useState<DashboardSummary[]>([]);
  const [pinOpen, setPinOpen] = useState(false);
  const [pinStatus, setPinStatus] = useState<"idle" | "saving" | "saved">("idle");
  const [newDashName, setNewDashName] = useState("");

  useEffect(() => {
    listTemplates().then(setTemplates).catch(() => setTemplates([]));
    getStudies(import.meta.env.VITE_DEFAULT_ACCOUNT || "demo_account").then((s) => {
      setStudies(s);
      if (s.length > 0) setStudyId(s[0]);
    }).catch(() => setStudies([]));
  }, []);

  const handleRender = async (templateId: string) => {
    if (!studyId) return;
    setLoading(true);
    setError("");
    setResult(null);
    try {
      const res = await renderTemplate(templateId, studyId);
      setResult({ templateId, template: res.template, rows: res.rows });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to render");
    } finally {
      setLoading(false);
    }
  };

  const handlePinOpen = async () => {
    setPinOpen(true);
    setPinStatus("idle");
    try {
      setDashboards(await listDashboards());
    } catch {
      setDashboards([]);
    }
  };

  const handlePin = async (dashboardId: string) => {
    if (!result) return;
    setPinStatus("saving");
    const tabConfig = {
      ...result.template,
      _template_id: result.templateId,
      _study_id: studyId,
    };
    try {
      await addTabToDashboard(
        dashboardId,
        String(result.template.title || "Template Visual"),
        `__template__:${result.templateId}`,
        tabConfig,
      );
      setPinStatus("saved");
      setTimeout(() => { setPinOpen(false); setPinStatus("idle"); }, 1500);
    } catch {
      setPinStatus("idle");
    }
  };

  const handleCreateAndPin = async () => {
    if (!newDashName.trim() || !result) return;
    setPinStatus("saving");
    try {
      const dash = await createDashboard(newDashName.trim());
      await handlePin(dash.id);
      setNewDashName("");
    } catch {
      setPinStatus("idle");
    }
  };

  return (
    <div className="page">
      <h1>Clinical Visual Templates</h1>

      <div style={{ display: "flex", gap: "1rem", alignItems: "flex-end", marginBottom: "1.25rem" }}>
        <div className="form-group" style={{ margin: 0 }}>
          <label>Study</label>
          <select
            value={studyId}
            onChange={(e) => { setStudyId(e.target.value); setResult(null); }}
            style={{ maxWidth: 250 }}
          >
            {studies.map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
        </div>
      </div>

      {templates.length === 0 && !loading && (
        <div className="empty-state">No templates available.</div>
      )}

      <div className="dashboard-grid">
        {templates.map((t) => (
          <button
            key={t.id}
            className="dashboard-card"
            onClick={() => handleRender(t.id)}
            disabled={loading || !studyId}
          >
            <h3 className="dashboard-card__name">{t.template_name}</h3>
            <span className="dashboard-card__meta">{t.description}</span>
          </button>
        ))}
      </div>

      {loading && <div className="empty-state" style={{ marginTop: "1rem" }}>Loading data for {studyId}...</div>}
      {error && <div className="error-banner" style={{ marginTop: "1rem" }}>{error}</div>}

      {result && (
        <div style={{ marginTop: "1rem" }}>
          {/* Add to Dashboard button */}
          <div style={{ display: "flex", justifyContent: "flex-end", marginBottom: "0.5rem", position: "relative" }}>
            <button className="chart-container__action" onClick={handlePinOpen}>
              {pinStatus === "saved" ? "Added" : "Add to Dashboard"}
            </button>

            {pinOpen && pinStatus !== "saved" && (
              <div className="pin-dropdown" style={{ top: "100%", right: 0, position: "absolute", marginTop: 4 }}>
                <div className="pin-dropdown__header">Add to dashboard</div>
                {dashboards.map((d) => (
                  <button key={d.id} className="pin-dropdown__item" onClick={() => handlePin(d.id)}>
                    <span className="pin-dropdown__item-name">{d.name}</span>
                    <span className="pin-dropdown__item-count">{d.tab_count} tab{d.tab_count !== 1 ? "s" : ""}</span>
                  </button>
                ))}
                <div className="pin-dropdown__create-form">
                  <input
                    type="text"
                    placeholder="New dashboard name"
                    value={newDashName}
                    onChange={(e) => setNewDashName(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && handleCreateAndPin()}
                  />
                  <button onClick={handleCreateAndPin} disabled={!newDashName.trim()}>Create</button>
                </div>
              </div>
            )}
            {pinStatus === "saved" && pinOpen && (
              <div className="pin-dropdown" style={{ top: "100%", right: 0, position: "absolute", marginTop: 4 }}>
                <div className="pin-dropdown__status pin-dropdown__status--success">Added to dashboard</div>
              </div>
            )}
          </div>

          {result.template.type === "swimmer" && (
            hasChartType(result.template, "swimmer")
              ? <SwimmerPlotTemplate rows={result.rows} config={result.template} />
              : null
          )}
        </div>
      )}
    </div>
  );
}
