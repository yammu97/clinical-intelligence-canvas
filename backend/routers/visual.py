"""
Dashboard and visual tab API endpoints.
"""

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.services import visual_store, db_executor, preference_store, template_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/dashboards", tags=["dashboards"])


# ── Request/Response models ──

class CreateDashboardRequest(BaseModel):
    name: str


class AddTabRequest(BaseModel):
    name: str
    sql: str
    visual_config: dict


class DashboardSummary(BaseModel):
    id: str
    name: str
    tab_count: int
    created_at: Optional[str] = None


# ── Endpoints ──

@router.get("", response_model=list[DashboardSummary])
async def list_dashboards():
    """List all dashboards (name + tab count, no tab details)."""
    return visual_store.list_dashboards()


@router.post("")
async def create_dashboard(req: CreateDashboardRequest):
    """Create a new empty dashboard."""
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="Dashboard name is required")
    dashboard = visual_store.create_dashboard(req.name.strip())
    return dashboard


# ── Templates (must be before /{dashboard_id} catch-all) ──

@router.get("/templates")
async def list_templates_route():
    """List all predefined visual templates."""
    return template_store.list_templates()


@router.get("/templates/{template_id}/render")
async def render_template_route(template_id: str, study_id: str):
    """Execute a template's SQL for a given study and return data + config."""
    if not study_id:
        raise HTTPException(status_code=400, detail="study_id is required")
    try:
        result = template_store.render_template(template_id, study_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Template execution failed: {str(e)}")
    if result is None:
        raise HTTPException(status_code=404, detail="Template not found")
    return result


@router.get("/{dashboard_id}")
async def get_dashboard(dashboard_id: str):
    """Get a full dashboard with all tabs."""
    dashboard = visual_store.get_dashboard(dashboard_id)
    if dashboard is None:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    return dashboard


@router.post("/{dashboard_id}/tabs")
async def add_tab(dashboard_id: str, req: AddTabRequest):
    """Add a visual tab to an existing dashboard."""
    tab = visual_store.add_tab(
        dashboard_id=dashboard_id,
        name=req.name.strip(),
        sql=req.sql,
        visual_config=req.visual_config,
    )
    if tab is None:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    return tab


@router.get("/{dashboard_id}/tabs/{tab_id}/refresh")
def refresh_tab(dashboard_id: str, tab_id: str, study_id: str):
    """Re-execute a saved tab's SQL and return fresh data + config."""
    if not study_id:
        raise HTTPException(status_code=400, detail="study_id is required")

    dashboard = visual_store.get_dashboard(dashboard_id)
    if dashboard is None:
        raise HTTPException(status_code=404, detail="Dashboard not found")

    tab = None
    for t in dashboard.get("tabs", []):
        if t["id"] == tab_id:
            tab = t
            break
    if tab is None:
        raise HTTPException(status_code=404, detail="Tab not found")

    try:
        rows, truncated = db_executor.execute_query(tab["sql"], study_id=study_id)
    except Exception as e:
        logger.error("TAB_REFRESH_FAILED", extra={
            "dashboard_id": dashboard_id, "tab_id": tab_id, "error": str(e),
        })
        raise HTTPException(status_code=500, detail="Failed to execute query")

    return {
        "tab": tab,
        "rows": rows,
        "truncated": truncated,
    }


# ── Preferences ──

class SavePreferenceRequest(BaseModel):
    columns: list[str]
    chart_type: str
    suggested_type: Optional[str] = None


@router.post("/preferences")
async def save_preference(req: SavePreferenceRequest):
    """Save a user's chart type preference for a column pattern."""
    preference_store.save_preference(
        req.columns, req.chart_type, suggested_type=req.suggested_type,
    )
    return {"status": "saved", "chart_type": req.chart_type}
