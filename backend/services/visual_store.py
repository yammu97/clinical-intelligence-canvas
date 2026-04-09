"""
Dashboard and visual tab storage.

JSON file persistence. Each dashboard has a name and a list of tabs.
Each tab holds a saved SQL query + visual config — enough to re-render
the chart with fresh data.

Production: move to Postgres. For now, JSON is fine.
"""

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger(__name__)

_STORE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "dashboards.json",
)


def _load() -> dict:
    if os.path.exists(_STORE_PATH):
        with open(_STORE_PATH) as f:
            return json.load(f)
    return {"dashboards": []}


def _save(data: dict) -> None:
    os.makedirs(os.path.dirname(_STORE_PATH), exist_ok=True)
    with open(_STORE_PATH, "w") as f:
        json.dump(data, f, indent=2, default=str)


def list_dashboards() -> list[dict]:
    """Return all dashboards with tab count (no tab details)."""
    store = _load()
    return [
        {
            "id": d["id"],
            "name": d["name"],
            "tab_count": len(d.get("tabs", [])),
            "created_at": d.get("created_at"),
        }
        for d in store["dashboards"]
    ]


def get_dashboard(dashboard_id: str) -> Optional[dict]:
    """Return a full dashboard with all tabs."""
    store = _load()
    for d in store["dashboards"]:
        if d["id"] == dashboard_id:
            return d
    return None


def create_dashboard(name: str) -> dict:
    """Create a new empty dashboard. Returns the dashboard object."""
    store = _load()
    dashboard = {
        "id": str(uuid.uuid4())[:8],
        "name": name,
        "tabs": [],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    store["dashboards"].append(dashboard)
    _save(store)
    logger.info("DASHBOARD_CREATED", extra={"dashboard_id": dashboard["id"], "dashboard_name": name})
    return dashboard


def add_tab(
    dashboard_id: str,
    name: str,
    sql: str,
    visual_config: dict[str, Any],
) -> Optional[dict]:
    """Add a visual tab to an existing dashboard.

    Args:
        dashboard_id: Target dashboard.
        name: Tab display name.
        sql: The SQL query that produces the data.
        visual_config: Full visual config (type, fields, colors, etc.).

    Returns:
        The created tab dict, or None if dashboard not found.
    """
    store = _load()
    for d in store["dashboards"]:
        if d["id"] == dashboard_id:
            tab = {
                "id": str(uuid.uuid4())[:8],
                "name": name,
                "sql": sql,
                "visual_config": visual_config,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            d["tabs"].append(tab)
            _save(store)
            logger.info("TAB_ADDED", extra={
                "dashboard_id": dashboard_id,
                "tab_id": tab["id"],
                "tab_name": name,
            })
            return tab
    return None
