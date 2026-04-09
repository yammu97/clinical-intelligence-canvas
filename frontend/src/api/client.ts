import type { ChartConfig, SavedChartConfig } from "../types/charts";

const BASE_URL = import.meta.env.VITE_API_URL || "http://localhost:8000";

// ── Types ──

export interface UploadResponse {
  file_id: string;
  account_id: string;
  study_id: string | null;
  filename: string;
}

export interface StudyRegistry {
  file_id: string;
  filename: string;
  uploaded_at: string;
}

export interface AccountRegistry {
  file_id: string;
  filename: string;
  uploaded_at: string;
  studies: Record<string, StudyRegistry>;
}

export interface RegistryResponse {
  accounts: Record<string, AccountRegistry>;
}

export interface NewSessionResponse {
  session_id: string;
}

export interface ChatMessageResponse {
  response: string;
  sql: string | null;
  phi_warning: string[] | null;
  session_id: string;
  awaiting_confirmation: boolean;
  executed_results: Record<string, unknown>[] | null;
  truncated: boolean;
  followup_response: string | null;
  followup_sql: string | null;
  followup_awaiting_confirmation: boolean;
  visual_config: ChartConfig | null;
  total_count: number | null;
  log_id: string | null;
  execution_mode: string | null;
  granularity: string | null;
  transparency_copy: string | null;
  next_actions: string[] | null;
}

// ── Feedback API ──

export async function sendFeedback(
  logId: string,
  rating: "up" | "down",
  correction?: string,
): Promise<void> {
  const resp = await fetch(`${BASE_URL}/chat/feedback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ log_id: logId, rating, correction }),
  });
  if (!resp.ok) throw new Error(`Feedback failed: ${resp.status}`);
}

// ── Admin API ──

export async function uploadSchema(
  accountId: string,
  file: File,
  studyId?: string
): Promise<UploadResponse> {
  const formData = new FormData();
  formData.append("account_id", accountId);
  formData.append("file", file);
  if (studyId) {
    formData.append("study_id", studyId);
  }

  const resp = await fetch(`${BASE_URL}/admin/upload`, {
    method: "POST",
    body: formData,
  });

  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || "Upload failed");
  }

  return resp.json();
}

export async function getRegistry(): Promise<RegistryResponse> {
  const resp = await fetch(`${BASE_URL}/admin/registry`);
  if (!resp.ok) {
    throw new Error("Failed to fetch registry");
  }
  return resp.json();
}

export async function getStudies(accountId: string): Promise<string[]> {
  const resp = await fetch(`${BASE_URL}/chat/studies?account_id=${encodeURIComponent(accountId)}`);
  if (!resp.ok) {
    throw new Error("Failed to fetch studies");
  }
  const data = await resp.json();
  return data.studies;
}

// ── Chat API ──

export async function createSession(
  accountId: string,
  studyId?: string
): Promise<NewSessionResponse> {
  const resp = await fetch(`${BASE_URL}/chat/session/new`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ account_id: accountId, study_id: studyId || null }),
  });

  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || "Failed to create session");
  }

  return resp.json();
}

export async function sendMessage(
  sessionId: string,
  message: string,
  persona: "technical" | "non_technical" = "non_technical"
): Promise<ChatMessageResponse> {
  const resp = await fetch(`${BASE_URL}/chat/message`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      session_id: sessionId,
      message,
      persona,
    }),
  });

  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || "Failed to send message");
  }

  return resp.json();
}

// ── Dashboard API ──

export interface DashboardSummary {
  id: string;
  name: string;
  tab_count: number;
  created_at: string | null;
}

export async function listDashboards(): Promise<DashboardSummary[]> {
  const resp = await fetch(`${BASE_URL}/dashboards`);
  if (!resp.ok) throw new Error("Failed to fetch dashboards");
  return resp.json();
}

export async function createDashboard(name: string): Promise<{ id: string; name: string }> {
  const resp = await fetch(`${BASE_URL}/dashboards`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || "Failed to create dashboard");
  }
  return resp.json();
}

export async function getDashboard(dashboardId: string): Promise<{
  id: string;
  name: string;
  tabs: { id: string; name: string; sql: string; visual_config: SavedChartConfig }[];
}> {
  const resp = await fetch(`${BASE_URL}/dashboards/${dashboardId}`);
  if (!resp.ok) throw new Error("Dashboard not found");
  return resp.json();
}

export async function refreshTab(
  dashboardId: string,
  tabId: string,
  studyId: string = "",
): Promise<{
  tab: { id: string; name: string; sql: string; visual_config: SavedChartConfig };
  rows: Record<string, unknown>[];
  truncated: boolean;
}> {
  const params = studyId ? `?study_id=${encodeURIComponent(studyId)}` : "";
  const resp = await fetch(`${BASE_URL}/dashboards/${dashboardId}/tabs/${tabId}/refresh${params}`);
  if (!resp.ok) throw new Error("Failed to refresh tab");
  return resp.json();
}

export async function addTabToDashboard(
  dashboardId: string,
  name: string,
  sql: string,
  visualConfig: SavedChartConfig,
): Promise<{ id: string; name: string }> {
  const resp = await fetch(`${BASE_URL}/dashboards/${dashboardId}/tabs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, sql, visual_config: visualConfig }),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || "Failed to add tab");
  }
  return resp.json();
}

// ── Preferences API ──

export async function savePreference(
  columns: string[],
  chartType: string,
  suggestedType?: string,
): Promise<void> {
  const resp = await fetch(`${BASE_URL}/dashboards/preferences`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      columns,
      chart_type: chartType,
      suggested_type: suggestedType || null,
    }),
  });
  if (!resp.ok) throw new Error(`Save preference failed: ${resp.status}`);
}

// ── Template API ──

export interface TemplateSummary {
  id: string;
  template_name: string;
  template_type: string;
  description: string;
}

export async function listTemplates(): Promise<TemplateSummary[]> {
  const resp = await fetch(`${BASE_URL}/dashboards/templates`);
  if (!resp.ok) throw new Error("Failed to fetch templates");
  return resp.json();
}

export async function renderTemplate(
  templateId: string,
  studyId: string,
): Promise<{
  template: ChartConfig;
  rows: Record<string, unknown>[];
  truncated: boolean;
}> {
  const resp = await fetch(
    `${BASE_URL}/dashboards/templates/${templateId}/render?study_id=${encodeURIComponent(studyId)}`,
  );
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || "Failed to render template");
  }
  return resp.json();
}
