"""
Feedback store — Phase 1+2: JSONL logging + read-back for learning.

Phase 1: Logs every Q-SQL-result tuple with thumbs up/down.
Phase 2: Reads back verified pairs (thumbs-up) and corrections
         (thumbs-down → next successful turn) for injection into
         the LLM's context. Closes the feedback loop.
"""

import fcntl
import json
import uuid
import logging
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

_LOG_PATH = Path(__file__).parent.parent / "data" / "feedback_log.jsonl"


def log_turn(session_id: str, study_id: str, question: str, result: dict) -> str:
    """Log a Q-SQL-result tuple after agent response. Returns log_id."""
    log_id = str(uuid.uuid4())[:12]
    entry = {
        "log_id": log_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "session_id": session_id,
        "study_id": study_id,
        "question": question,
        "sql": result.get("sql"),
        "executed": result.get("executed_results") is not None,
        "row_count": len(result["executed_results"]) if result.get("executed_results") else 0,
        "truncated": result.get("truncated", False),
        "chart_type": result.get("visual_config", {}).get("type") if result.get("visual_config") else None,
        "worth_learning": result.get("worth_learning", False),
        "previous_sql": result.get("_previous_sql"),
        "rating": None,
        "correction": None,
        "verified": False,
    }
    _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(_LOG_PATH, "a") as f:
        f.write(json.dumps(entry) + "\n")
    return log_id


def log_feedback(log_id: str, rating: str, correction: str = None) -> bool:
    """Update an existing log entry with user feedback. File-locked for concurrency."""
    if not _LOG_PATH.exists():
        return False
    with open(_LOG_PATH, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            lines = f.read().strip().split("\n")
            updated = False
            new_lines = []
            for line in lines:
                entry = json.loads(line)
                if entry.get("log_id") == log_id:
                    entry["rating"] = rating
                    entry["correction"] = correction
                    entry["feedback_at"] = datetime.now(timezone.utc).isoformat()
                    updated = True
                new_lines.append(json.dumps(entry))
            if updated:
                f.seek(0)
                f.truncate()
                f.write("\n".join(new_lines) + "\n")
                logger.info("FEEDBACK_LOGGED", extra={"log_id": log_id, "rating": rating})
            return updated
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _load_all_entries() -> list[dict]:
    """Load all JSONL entries. Returns empty list if file missing."""
    if not _LOG_PATH.exists():
        return []
    try:
        return [json.loads(line) for line in _LOG_PATH.read_text().strip().split("\n") if line.strip()]
    except Exception:
        return []


_TTL_DAYS = 90


def load_verified_pairs(study_id: str, limit: int = 5) -> list[dict]:
    """Load verified Q→SQL pairs for a study. These become few-shot examples.

    Gates (all must pass):
    - rating == "up"
    - executed == true (SQL was actually run, not just proposed)
    - row_count > 0 (returned data)
    - worth_learning == true (LLM judged it complex enough)
    - age < 90 days (TTL)
    - verified == true (admin-approved) OR worth_learning == true (auto-approved for complex queries)

    Returns list of {"question": str, "sql": str} dicts, most recent first.
    """
    entries = _load_all_entries()
    cutoff = datetime.now(timezone.utc).isoformat()[:10]  # YYYY-MM-DD
    pairs = []
    for e in reversed(entries):
        # Study match (or cross-study if verified)
        if e.get("study_id") != study_id and not e.get("verified"):
            continue
        if e.get("rating") != "up":
            continue
        if not e.get("executed") or e.get("row_count", 0) == 0:
            continue
        if not e.get("worth_learning") and not e.get("verified"):
            continue
        if not e.get("sql"):
            continue
        # TTL check
        ts = e.get("timestamp", "")[:10]
        if ts and (datetime.fromisoformat(cutoff) - datetime.fromisoformat(ts)).days > _TTL_DAYS:
            continue
        pairs.append({"question": e["question"], "sql": e["sql"]})
        if len(pairs) >= limit:
            break
    return pairs


def _extract_select_clause(sql: str) -> str:
    """Extract normalized SELECT columns for comparison."""
    import re
    match = re.search(r'SELECT\s+(.*?)\s+FROM', sql, re.IGNORECASE | re.DOTALL)
    return match.group(1).strip().lower() if match else sql.lower()[:100]


def _find_original_question(entries: list[dict], idx: int) -> str:
    """Walk back from a 'yes' confirmation to find the original question."""
    confirm_words = {"yes", "y", "yep", "yeah", "go", "run", "proceed", "sure", "ok", "confirm"}
    for i in range(idx, -1, -1):
        q = entries[i].get("question", "").strip().lower()
        if q not in confirm_words and len(q) > 5:
            return entries[i]["question"]
    return entries[idx]["question"]


def load_corrections(study_id: str, limit: int = 3) -> list[dict]:
    """Load correction pairs for a study. Two sources:

    Source 1 (agent signal): refine_query tool stores previous_sql automatically.
    The tool choice IS the correction — previous SQL was wrong, new SQL is the fix.

    Source 2 (explicit signal): thumbs-down paired with next successful turn
    that has DIFFERENT SELECT columns in the same session.

    Both filtered by 90-day TTL.
    Returns list of {"question": str, "rejected_sql": str, "corrected_sql": str} dicts.
    """
    entries = _load_all_entries()
    cutoff = datetime.now(timezone.utc).isoformat()[:10]
    corrections = []

    # Source 1: refine_query auto-logged corrections (previous_sql field)
    for e in reversed(entries):
        if e.get("study_id") != study_id:
            continue
        if not e.get("previous_sql") or not e.get("sql"):
            continue
        ts = e.get("timestamp", "")[:10]
        if ts and (datetime.fromisoformat(cutoff) - datetime.fromisoformat(ts)).days > _TTL_DAYS:
            continue
        rejected_select = _extract_select_clause(e["previous_sql"])
        corrected_select = _extract_select_clause(e["sql"])
        if rejected_select != corrected_select:
            corrections.append({
                "question": e["question"],
                "rejected_sql": e["previous_sql"],
                "corrected_sql": e["sql"],
            })
        if len(corrections) >= limit:
            return corrections

    # Source 2: thumbs-down → next different successful turn
    by_session: dict[str, list[dict]] = {}
    for e in entries:
        by_session.setdefault(e.get("session_id", ""), []).append(e)

    for session_entries in by_session.values():
        for i, e in enumerate(session_entries):
            if e.get("study_id") != study_id or e.get("rating") != "down":
                continue
            if not e.get("sql"):
                continue
            ts = e.get("timestamp", "")[:10]
            if ts and (datetime.fromisoformat(cutoff) - datetime.fromisoformat(ts)).days > _TTL_DAYS:
                continue
            rejected_sql = e["sql"].strip()
            rejected_select = _extract_select_clause(rejected_sql)
            for j in range(i + 1, len(session_entries)):
                nxt = session_entries[j]
                nxt_sql = (nxt.get("sql") or "").strip()
                if not nxt_sql or nxt.get("row_count", 0) == 0:
                    continue
                if _extract_select_clause(nxt_sql) != rejected_select:
                    question = _find_original_question(session_entries, i)
                    corrections.append({
                        "question": question,
                        "rejected_sql": rejected_sql,
                        "corrected_sql": nxt_sql,
                    })
                    break
            if len(corrections) >= limit:
                return corrections
    return corrections
