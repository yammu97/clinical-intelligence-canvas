"""
Build visual configs from query results.

Pure math — no LLM calls. Detects what chart fits the data,
computes field mappings, generates insight text.

Eventually the LLM will generate these configs directly.
This heuristic layer is the fallback / bootstrap.
"""

from collections import Counter
from typing import Any, Optional


def _compute_top_category_insight(
    rows: list[dict[str, Any]],
    x_field: str,
    stack_field: Optional[str] = None,
    value_field: Optional[str] = None,
) -> str:
    """Compute insight: top category + optional severity breakdown.

    Handles both raw rows (count each row) and pre-aggregated rows
    (sum the value_field column).

    Args:
        rows: Query result rows.
        x_field: Column used for the X axis (categories).
        stack_field: Column used for stacking (optional).
        value_field: Column with pre-aggregated counts (optional).

    Returns:
        Insight string, or empty string if insufficient data.
    """
    if not rows:
        return ""

    def _row_value(row: dict) -> int:
        if value_field and row.get(value_field) is not None:
            try:
                return int(row[value_field])
            except (ValueError, TypeError):
                return 1
        return 1

    # Sum by x_field
    cat_counts: Counter[str] = Counter()
    total = 0
    for row in rows:
        cat = str(row.get(x_field) or "Unknown")
        v = _row_value(row)
        cat_counts[cat] += v
        total += v

    if not cat_counts or total == 0:
        return ""

    top_cat, top_count = cat_counts.most_common(1)[0]
    top_pct = round(100 * top_count / total)

    parts = [f"{top_cat} is the most frequently reported category ({top_pct}% of all events)."]

    # If there's a stack field, look for high-severity values
    if stack_field:
        severe_keywords = {"SEVERE", "LIFE THREATENING", "FATAL", "GRADE 3",
                           "GRADE 4", "GRADE 5", "HIGH", "ABNORMAL"}
        severe_count = 0
        for row in rows:
            val = str(row.get(stack_field) or "").upper()
            if any(kw in val for kw in severe_keywords):
                severe_count += _row_value(row)
        if severe_count > 0:
            severe_pct = round(100 * severe_count / total)
            parts.append(f"{severe_pct}% are Grade 3 or higher.")

    return " ".join(parts)


# Severity color palette
_SEVERITY_COLORS = {
    "MILD": "#36B37E",
    "MODERATE": "#FFAB00",
    "SEVERE": "#DE350B",
    "LIFE THREATENING": "#BF2600",
    "FATAL": "#6B778C",
    "NOT AVAILABLE": "#97A0AF",
}


def _build_color_map(rows: list[dict[str, Any]], stack_field: str) -> dict:
    """Build a color map for unique values in the stack field.

    Uses known severity colors when possible, auto-assigns for others.
    """
    values = set()
    for row in rows:
        val = str(row.get(stack_field) or "Unknown").upper()
        values.add(val)

    auto_colors = ["#0052CC", "#00875A", "#FF991F", "#DE350B",
                   "#6554C0", "#00B8D9", "#FF5630", "#36B37E"]
    color_map = {}
    auto_idx = 0

    for val in sorted(values):
        if val in _SEVERITY_COLORS:
            color_map[val] = _SEVERITY_COLORS[val]
        else:
            color_map[val] = auto_colors[auto_idx % len(auto_colors)]
            auto_idx += 1

    return color_map


def build_visual_config(
    sql: str,
    rows: list[dict[str, Any]],
) -> Optional[dict]:
    """Detect what visual fits the data and return a full config.

    Heuristic detection — checks column names in the result set
    to determine chart type and field mappings.

    Eventually the LLM will generate this config directly.

    Args:
        sql: The executed SQL query.
        rows: Query result rows.

    Returns:
        Visual config dict or None if no visual fits.
    """
    if not rows or not sql:
        return None

    raw_columns = list(rows[0].keys())

    # Normalize: "Body System" → "body_system", "Number of Events" → "number_of_events"
    def _norm(col: str) -> str:
        return col.lower().replace(" ", "_")

    # Map normalized name → original column name
    col_map = {_norm(c): c for c in raw_columns}
    columns = set(col_map.keys())

    # --- Pattern: data with category + grouping → stacked bar ---
    x_field = None
    stack_field = None

    # Detect category field (X axis) — includes common SQL aliases
    for candidate in ["aebodsys", "body_system", "aesoc", "soc",
                       "lbtestcd", "lbtest", "lab_test",
                       "mhterm", "cmtrt", "egtestcd"]:
        if candidate in columns:
            x_field = col_map[candidate]  # use original column name
            break

    # Detect stack/group field — includes common SQL aliases
    for candidate in ["aesev", "severity", "aeser", "seriousness",
                       "lbnrind", "normal_range", "egstresc"]:
        if candidate in columns:
            stack_field = col_map[candidate]
            break

    # Detect pre-aggregated value field (COUNT/SUM result)
    value_field = None
    for candidate in ["event_count", "count", "ae_count", "total",
                       "num_events", "number_of_events", "number_of_patients", "n"]:
        if candidate in columns:
            value_field = col_map[candidate]
            break

    if x_field and stack_field:
        # Human-readable labels
        field_labels = {
            "aebodsys": "Body System", "body_system": "Body System",
            "aesoc": "System Organ Class", "soc": "System Organ Class",
            "aesev": "severity", "severity": "severity",
            "aeser": "seriousness", "seriousness": "seriousness",
            "lbtestcd": "Lab Test", "lbtest": "Lab Test", "lab_test": "Lab Test",
            "lbnrind": "normal range indicator", "normal_range": "normal range indicator",
            "mhterm": "Medical History Term",
            "cmtrt": "Concomitant Medication",
            "egtestcd": "ECG Test",
            "egstresc": "result category",
        }

        x_label = field_labels.get(x_field, x_field)
        stack_label = field_labels.get(stack_field, stack_field)

        return {
            "type": "stacked_bar",
            "x_field": x_field,
            "stack_field": stack_field,
            "value_field": value_field,
            "title": f"Distribution by {x_label}",
            "subtitle": f"Grouped by {stack_label}",
            "suggestion": (
                f"I'd suggest a stacked bar chart \u2014 count by {x_label}, "
                f"colored by {stack_label}. This shows which categories are "
                f"most common and how they break down."
            ),
            "insight": _compute_top_category_insight(rows, x_field, stack_field, value_field),
            "color_map": _build_color_map(rows, stack_field),
        }

    return None
