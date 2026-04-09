"""
Predefined visual template store.

Loads template configs from JSON files. Each template has a stored SQL
query (with {study_id} placeholder) + field mappings + display config.

Customers can edit the JSON to adjust SQL, column names, colors, etc.
"""

import json
import logging
import os
from typing import Any, Optional

from backend.services import db_executor

logger = logging.getLogger(__name__)

_TEMPLATES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "templates",
)


def _load_template(template_id: str) -> Optional[dict]:
    """Load a template config from JSON file."""
    # template_id maps to filename (without .json)
    path = os.path.join(_TEMPLATES_DIR, f"{template_id}.json")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def list_templates() -> list[dict]:
    """List all available templates (name + type, no SQL)."""
    templates = []
    if not os.path.exists(_TEMPLATES_DIR):
        return templates
    for fname in sorted(os.listdir(_TEMPLATES_DIR)):
        if not fname.endswith(".json"):
            continue
        path = os.path.join(_TEMPLATES_DIR, fname)
        try:
            with open(path) as f:
                t = json.load(f)
            templates.append({
                "id": t["id"],
                "template_name": t["name"],
                "template_type": t["type"],
                "description": t.get("description", ""),
            })
        except Exception as e:
            logger.warning("TEMPLATE_LOAD_ERROR", extra={
                "file": fname, "error": str(e),
            })
    return templates


def render_template(
    template_id: str,
    study_id: str,
    overrides: Optional[dict] = None,
) -> Optional[dict]:
    """Execute a template's SQL and return data + config.

    Args:
        template_id: Template filename without .json (e.g., "swimmer").
        study_id: Study to filter on (replaces {study_id} in SQL).
        overrides: Optional config overrides (e.g., uln_source, uln_values).

    Returns:
        Dict with keys: template, rows, truncated. Or None if not found.
    """
    template = _load_template(template_id)
    if template is None:
        return None

    # Merge overrides into configurable defaults
    cfg = {**template.get("configurable", {}), **(overrides or {})}

    # Substitute study_id into SQL (validated at API boundary + here)
    from backend.services.guardrail import validate_identifier
    sql = template["sql"].replace("{study_id}", validate_identifier(study_id))

    # Parameterized substitutions for eDISH-type templates
    if "{baseline_filter}" in sql:
        if cfg.get("baseline") == "exclude":
            sql = sql.replace(
                "{baseline_filter}",
                "AND (isbaselinevisit IS NULL OR isbaselinevisit = false)",
            )
        else:
            sql = sql.replace("{baseline_filter}", "")

    if "{uln_fallback}" in sql:
        uln_src = cfg.get("uln_source", "data")
        if uln_src in ("fda_default", "custom"):
            vals = cfg.get("uln_values", {})
            parts = " ".join(
                f"WHEN '{validate_identifier(k)}' THEN {float(v)}" for k, v in vals.items()
            )
            sql = sql.replace("{uln_fallback}", f"CASE UPPER(lbtestcd) {parts} ELSE NULL END")
        else:
            sql = sql.replace("{uln_fallback}", "NULL")

    logger.info("TEMPLATE_RENDER", extra={
        "template_id": template_id,
        "study_id": study_id,
        "sql_length": len(sql),
    })

    try:
        rows, truncated = db_executor.execute_query(sql)
    except Exception as e:
        logger.error("TEMPLATE_SQL_FAILED", extra={
            "template_id": template_id,
            "study_id": study_id,
            "error": str(e),
        })
        raise

    # Build config for frontend — copy all display-relevant keys
    config = {"type": template["type"], "title": template["title"]}
    _DISPLAY_KEYS = (
        "field_map", "tooltip_fields", "colors", "status_markers",
        "sort_by", "reference_lines", "quadrant_labels", "configurable",
        "x_title", "y_title",
        "lanes", "markers", "status",
    )
    for key in _DISPLAY_KEYS:
        if key in template:
            config[key] = template[key]

    # Apply overrides to configurable block in the returned config
    if overrides and "configurable" in config:
        config["configurable"] = {**config["configurable"], **overrides}

    # Flatten field_map for types where frontend expects flat keys
    if template["type"] in ("scatter", "waterfall", "line"):
        config.update(template.get("field_map", {}))

    # Dynamic field_map for eDISH: map analytes + color_by to actual columns
    analyte_map = template.get("analyte_field_map", {})
    if analyte_map and cfg.get("analytes"):
        x_analyte = cfg["analytes"].get("x", "ALT")
        y_analyte = cfg["analytes"].get("y", "BILI")
        if x_analyte in analyte_map:
            config["x_field"] = analyte_map[x_analyte]
        if y_analyte in analyte_map:
            config["y_field"] = analyte_map[y_analyte]
    if cfg.get("color_by") == "sex":
        config["color_field"] = "gender"

    # Update reference lines from thresholds config
    if cfg.get("thresholds") and "reference_lines" in config:
        for ref in config["reference_lines"]:
            if ref["axis"] == "x" and "x" in cfg["thresholds"]:
                ref["value"] = cfg["thresholds"]["x"]
                ref["label"] = f"{cfg['analytes']['x']} {cfg['thresholds']['x']}xULN"
            elif ref["axis"] == "y" and "y" in cfg["thresholds"]:
                ref["value"] = cfg["thresholds"]["y"]
                ref["label"] = f"{cfg['analytes']['y']} {cfg['thresholds']['y']}xULN"

    return {
        "template": config,
        "rows": rows,
        "truncated": truncated,
    }
