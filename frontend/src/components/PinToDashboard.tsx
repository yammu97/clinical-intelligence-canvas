import { useState, useEffect, useRef } from "react";
import {
  listDashboards,
  createDashboard,
  addTabToDashboard,
  savePreference,
  type DashboardSummary,
} from "../api/client";
import type { ChartConfig } from "../types/charts";
interface PinToDashboardProps {
  config: ChartConfig;
  sql: string;
  columns?: string[];
  suggestedType?: string;
}

export default function PinToDashboard({ config, sql, columns, suggestedType }: PinToDashboardProps) {
  const [open, setOpen] = useState(false);
  const [dashboards, setDashboards] = useState<DashboardSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [newName, setNewName] = useState(config.title || "");
  const [status, setStatus] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const dropdownRef = useRef<HTMLDivElement>(null);

  // Close dropdown on outside click
  useEffect(() => {
    if (!open) return;
    const handler = (e: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target as Node)) {
        setOpen(false);
        setCreating(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [open]);

  const handleOpen = async () => {
    if (open) {
      setOpen(false);
      return;
    }
    setOpen(true);
    setLoading(true);
    setStatus("idle");
    try {
      const list = await listDashboards();
      setDashboards(list);
    } catch {
      setDashboards([]);
    } finally {
      setLoading(false);
    }
  };

  const handlePin = async (dashboardId: string) => {
    setStatus("saving");
    try {
      await addTabToDashboard(dashboardId, config.title, sql, config);
      if (columns?.length) savePreference(columns, config.type, suggestedType);
      setStatus("saved");
      setTimeout(() => {
        setOpen(false);
        setStatus("idle");
      }, 1500);
    } catch {
      setStatus("error");
    }
  };

  const handleCreateAndPin = async () => {
    if (!newName.trim()) return;
    setStatus("saving");
    try {
      const dashboard = await createDashboard(newName.trim());
      await addTabToDashboard(dashboard.id, config.title, sql, config);
      if (columns?.length) savePreference(columns, config.type, suggestedType);
      setStatus("saved");
      setNewName("");
      setCreating(false);
      setTimeout(() => {
        setOpen(false);
        setStatus("idle");
      }, 1500);
    } catch {
      setStatus("error");
    }
  };

  return (
    <div className="pin-to-dashboard" ref={dropdownRef}>
      <button
        className="chart-container__action"
        onClick={handleOpen}
      >
        {status === "saved" ? "Pinned" : "Pin to Dashboard"}
      </button>

      {open && (
        <div className="pin-dropdown">
          {status === "saving" && (
            <div className="pin-dropdown__status">Saving...</div>
          )}
          {status === "saved" && (
            <div className="pin-dropdown__status pin-dropdown__status--success">
              Pinned successfully
            </div>
          )}
          {status === "error" && (
            <div className="pin-dropdown__status pin-dropdown__status--error">
              Failed to save
            </div>
          )}

          {status === "idle" && (
            <>
              <div className="pin-dropdown__header">Add to dashboard</div>

              {loading ? (
                <div className="pin-dropdown__loading">Loading...</div>
              ) : (
                <>
                  {dashboards.length > 0 && (
                    <div className="pin-dropdown__list">
                      {dashboards.map((d) => (
                        <button
                          key={d.id}
                          className="pin-dropdown__item"
                          onClick={() => handlePin(d.id)}
                        >
                          <span className="pin-dropdown__item-name">{d.name}</span>
                          <span className="pin-dropdown__item-count">
                            {d.tab_count} tab{d.tab_count !== 1 ? "s" : ""}
                          </span>
                        </button>
                      ))}
                    </div>
                  )}

                  {!creating ? (
                    <button
                      className="pin-dropdown__create-btn"
                      onClick={() => setCreating(true)}
                    >
                      + Create new dashboard
                    </button>
                  ) : (
                    <div className="pin-dropdown__create-form">
                      <input
                        type="text"
                        placeholder="Dashboard name"
                        value={newName}
                        onChange={(e) => setNewName(e.target.value)}
                        onKeyDown={(e) => e.key === "Enter" && handleCreateAndPin()}
                        autoFocus
                      />
                      <button onClick={handleCreateAndPin} disabled={!newName.trim()}>
                        Create & Pin
                      </button>
                    </div>
                  )}
                </>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
