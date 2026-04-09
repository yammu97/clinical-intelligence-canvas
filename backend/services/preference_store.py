"""
User chart type preferences with reasoning.

Stores corrections as rich objects: what the LLM suggested,
what the user chose, and why. These are used as few-shot
examples in future analyze_results calls so the LLM learns
from past corrections.

Column pattern = sorted, lowercased column names joined by "|".
"""

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger(__name__)

_STORE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "preferences.json",
)


def _load() -> dict:
    if os.path.exists(_STORE_PATH):
        with open(_STORE_PATH) as f:
            return json.load(f)
    return {"corrections": [], "patterns": {}}


def _save(data: dict) -> None:
    os.makedirs(os.path.dirname(_STORE_PATH), exist_ok=True)
    with open(_STORE_PATH, "w") as f:
        json.dump(data, f, indent=2, default=str)


def _make_key(columns: list[str]) -> str:
    """Normalize column names into a stable key."""
    return "|".join(sorted(c.lower().strip() for c in columns))


def get_preference(columns: list[str]) -> Optional[str]:
    """Look up stored chart type for a column pattern."""
    key = _make_key(columns)
    store = _load()
    pref = store["patterns"].get(key)
    if pref:
        logger.info("PREFERENCE_HIT", extra={
            "pattern": key, "chart_type": pref["chart_type"],
        })
    return pref["chart_type"] if pref else None


def save_preference(
    columns: list[str],
    chart_type: str,
    suggested_type: Optional[str] = None,
    query: Optional[str] = None,
) -> None:
    """Save a user's chart type choice with context.

    If the user chose differently from the LLM suggestion, this is
    stored as a correction that becomes a few-shot example for future calls.
    """
    key = _make_key(columns)
    store = _load()

    # Update the quick-lookup pattern
    store["patterns"][key] = {
        "chart_type": chart_type,
        "columns": sorted(c.lower().strip() for c in columns),
    }

    # Store as a correction if the user overrode the LLM suggestion
    is_correction = suggested_type and suggested_type != chart_type
    if is_correction:
        store["corrections"].append({
            "columns": sorted(c.lower().strip() for c in columns),
            "pattern": key,
            "suggested": suggested_type,
            "corrected": chart_type,
            "query": query or "",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        # Keep only last 50 corrections
        store["corrections"] = store["corrections"][-50:]

    _save(store)
    logger.info("PREFERENCE_SAVED", extra={
        "pattern": key,
        "chart_type": chart_type,
        "was_correction": is_correction,
    })


def get_few_shot_examples(max_examples: int = 5) -> str:
    """Build few-shot correction examples for injection into LLM prompts.

    Returns a formatted string of past corrections that the LLM
    can learn from. Returns empty string if no corrections exist.
    """
    store = _load()
    corrections = store.get("corrections", [])
    if not corrections:
        return ""

    # Deduplicate by pattern — keep the latest correction per pattern
    seen = {}
    for c in corrections:
        seen[c["pattern"]] = c
    unique = list(seen.values())[-max_examples:]

    if not unique:
        return ""

    lines = ["Past user corrections (apply these rules):"]
    for c in unique:
        cols = ", ".join(c["columns"])
        lines.append(
            f"- Columns [{cols}]: LLM suggested {c['suggested']}, "
            f"user chose {c['corrected']}."
        )

    return "\n".join(lines)


def list_preferences() -> dict:
    """Return all stored preferences and corrections."""
    return _load()
