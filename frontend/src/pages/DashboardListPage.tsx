import { useState, useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { listDashboards, type DashboardSummary } from "../api/client";
import "../styles/clinical.css";

export default function DashboardListPage() {
  const [dashboards, setDashboards] = useState<DashboardSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const navigate = useNavigate();

  useEffect(() => {
    listDashboards()
      .then(setDashboards)
      .catch(() => setDashboards([]))
      .finally(() => setLoading(false));
  }, []);

  return (
    <div className="page">
      <h1>Dashboards</h1>

      {loading && <div className="empty-state">Loading...</div>}

      {!loading && dashboards.length === 0 && (
        <div className="dashboard-empty">
          <p className="empty-state">No dashboards yet.</p>
          <p className="empty-state">
            Ask a question in Chat, generate a visual, and pin it to create your first dashboard.
          </p>
        </div>
      )}

      {!loading && dashboards.length > 0 && (
        <div className="dashboard-grid">
          {dashboards.map((d) => (
            <button
              key={d.id}
              className="dashboard-card"
              onClick={() => navigate(`/dashboards/${d.id}`)}
            >
              <h3 className="dashboard-card__name">{d.name}</h3>
              <span className="dashboard-card__meta">
                {d.tab_count} visual{d.tab_count !== 1 ? "s" : ""}
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
