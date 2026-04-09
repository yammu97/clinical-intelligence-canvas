"""
Agent loop orchestrator.

Uses Claude tool-calling for agentic reasoning. The LLM decides when to
explore data silently (execute_query) vs present to user (propose_query).
Skills provide domain knowledge; tools provide agency.
"""

import json
import logging
import os
import re
from typing import Any, Optional

import yaml
import anthropic

from backend.config import MODEL_SONNET, MODEL_HAIKU, BETAS_ALL
from backend.models.schemas import (
    AgentPlan,
    Goal,
    GoalType,
    Persona,
    StepResult,
)
from backend.services import session_manager, skill_runner, db_executor, template_store
from backend.services.file_registry import resolve_file_id
from backend.services.guardrail import GuardrailError, detect_phi, validate_sql, validate_identifier
from backend.services import feedback_store

logger = logging.getLogger(__name__)

# ── Schema knowledge (loaded once, used by evaluator) ──

_schema_cache: Optional[dict[str, list[str]]] = None
_schema_detail_cache: Optional[dict] = None
_schema_summary_cache: Optional[str] = None


def _load_schema() -> dict[str, list[str]]:
    """Load table→columns map from the schema YAML. Cached after first load.

    Returns:
        Dict mapping table name (uppercase) to list of column names (lowercase).
    """
    global _schema_cache, _schema_detail_cache
    if _schema_cache is not None:
        return _schema_cache

    project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    _SCHEMA_FILENAME = "clinical_trial_sdtm_schema.yaml"
    candidates = [_SCHEMA_FILENAME]
    for name in candidates:
        path = os.path.join(project_root, name)
        if os.path.isfile(path):
            try:
                with open(path) as f:
                    data = yaml.safe_load(f)
                schema_map = {}
                detail_map = {}
                for table in data.get("tables", []):
                    tname = table["table"].upper()
                    cols = []
                    col_details = {}
                    for c in table.get("columns", []):
                        cname = c["column"].lower()
                        cols.append(cname)
                        detail = {}
                        if c.get("sample_values"):
                            detail["values"] = c["sample_values"]
                        if c.get("description"):
                            detail["desc"] = c["description"]
                        if detail:
                            col_details[cname] = detail
                    schema_map[tname] = cols
                    detail_map[tname] = {
                        "desc": table.get("description", ""),
                        "columns": col_details,
                    }
                _schema_cache = schema_map
                _schema_detail_cache = detail_map
                logger.info("SCHEMA_LOADED", extra={"tables": len(schema_map), "path": path})
                return _schema_cache
            except Exception as e:
                logger.warning("SCHEMA_LOAD_FAILED", extra={"error": str(e), "path": path})

    _schema_cache = {}
    _schema_detail_cache = {}
    return _schema_cache


def _schema_summary_for_evaluator() -> str:
    """Build a compact table/column listing with sample values for key columns.
    Cached after first call — the static schema doesn't change at runtime."""
    global _schema_summary_cache
    if _schema_summary_cache is not None:
        return _schema_summary_cache
    _load_schema()
    if not _schema_cache:
        return "Schema not available."
    details = _schema_detail_cache or {}
    lines = []
    for table, cols in _schema_cache.items():
        tbl_detail = details.get(table, {})
        tbl_desc = tbl_detail.get("desc", "")
        col_details = tbl_detail.get("columns", {})

        # Table header with description
        header = f"\n{table}"
        if tbl_desc:
            header += f" — {tbl_desc[:120]}"
        lines.append(header)

        # Columns — show sample_values inline for columns that have them
        col_parts = []
        for c in cols:
            cd = col_details.get(c, {})
            vals = cd.get("values")
            if vals:
                col_parts.append(f"  {c} [{', '.join(str(v) for v in vals[:5])}]")
            else:
                col_parts.append(f"  {c}")
        lines.append("\n".join(col_parts))

    _schema_summary_cache = "\n".join(lines)
    return _schema_summary_cache


# ── Agent tools ──
# The LLM decides when to use each. No regex needed.

AGENT_TOOLS = [
    {
        "name": "execute_query",
        "description": (
            "Execute a SQL query silently and return results to yourself. "
            "The user does NOT see this. Use for exploration: checking "
            "actual data values (e.g., what arm names exist, what AE terms "
            "contain 'infusion'). Results come back to you only."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "SQL query to execute"},
                "purpose": {"type": "string", "description": "Why you need this (for logging)"},
            },
            "required": ["sql", "purpose"],
        },
    },
    {
        "name": "propose_query",
        "description": (
            "Present a FINAL SQL query to the user for confirmation. "
            "The user sees the SQL and can approve or adjust. Only call "
            "this when you are confident the query answers the question. "
            "Do exploration via execute_query first if needed."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "The final SQL query"},
                "explanation": {
                    "type": "string",
                    "description": "Plain English explanation for the user",
                },
                "phi_warning": {
                    "type": "boolean",
                    "description": "True if query returns patient identifiers",
                },
                "worth_learning": {
                    "type": "boolean",
                    "description": "True if this query is complex enough to learn from (multi-join, >2 tables, non-trivial filters). False for simple COUNTs or single-table queries.",
                },
                "next_actions": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": [
                            "Show subject-level details",
                            "Break down by visit",
                            "Break down by treatment arm",
                            "Show extreme cases",
                            "Show trend over time",
                        ],
                    },
                    "description": "Select relevant drill-down options from the allowed set",
                },
            },
            "required": ["sql", "explanation"],
        },
    },
    {
        "name": "clarify_with_user",
        "description": (
            "Ask the user for clarification when the question is ambiguous. "
            "Use when exploration reveals multiple possible interpretations, "
            "or when the question spans multiple data domains and you would "
            "need 3+ exploration rounds to resolve the ambiguity. One "
            "clarification is cheaper than multiple exploration rounds."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "The clarification question to ask the user",
                },
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Concrete options the user can choose from (if applicable)",
                },
            },
            "required": ["question"],
        },
    },
    {
        "name": "present_answer",
        "description": (
            "Present a text answer to the user. Use for greetings, "
            "schema explanations, or when you already have aggregate data "
            "from execute_query and can answer directly without confirmation."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "response": {"type": "string", "description": "Response text for the user"},
                "requested_mode": {
                    "type": "string",
                    "enum": ["auto_summary", "confirmed_detail", "clarify"],
                    "description": "auto_summary if answering with aggregate/non-PHI data, confirmed_detail if subject-level data should be proposed for confirmation, clarify if asking the user",
                },
                "next_actions": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": [
                            "Show subject-level details",
                            "Break down by visit",
                            "Break down by treatment arm",
                            "Show extreme cases",
                            "Show trend over time",
                        ],
                    },
                    "description": "Select relevant drill-down options from the allowed set",
                },
            },
            "required": ["response"],
        },
    },
    {
        "name": "suggest_template",
        "description": (
            "Render a predefined clinical visual template. Use when the user "
            "asks for a well-known clinical visualization (eDISH, swimmer plot). "
            "The template has pre-built SQL and config — no need to write SQL."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "template_id": {
                    "type": "string",
                    "description": "Template ID (e.g., edish_v1, swimmer_plot_v1)",
                },
                "explanation": {
                    "type": "string",
                    "description": "Plain English explanation for the user",
                },
                "overrides": {
                    "type": "object",
                    "description": "Optional config overrides (e.g., uln_source, uln_values, color_by)",
                },
            },
            "required": ["template_id", "explanation"],
        },
    },
    {
        "name": "refine_query",
        "description": (
            "Modify the PREVIOUS SQL query. Use when the user wants to "
            "add/remove columns, change filters, add joins, pivot, or "
            "re-sort. The system provides the previous query's structure. "
            "PRESERVE all existing columns and filters unless the user "
            "explicitly asks to change them."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sql": {
                    "type": "string",
                    "description": "The complete modified SQL query",
                },
                "explanation": {
                    "type": "string",
                    "description": "What was changed and why",
                },
                "changes_only": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List only what changed (e.g., 'added JOIN RPT_EX', 'added GROUP BY exdose')",
                },
                "worth_learning": {
                    "type": "boolean",
                    "description": "True if the refined query is complex enough to learn from.",
                },
            },
            "required": ["sql", "explanation", "changes_only"],
        },
    },
]

_MAX_TOOL_ROUNDS = 10
_MAX_CACHE_ENTRIES = 50
_TERMINAL_ONLY_ROUND = 5

_AGENT_SYSTEM_ADDENDUM = (
    "\n\n## TOOL USAGE (MANDATORY)\n\n"
    "You have five tools. You MUST use them — never write SQL in text.\n\n"
    "1. **execute_query** — Run SQL silently (user sees nothing). "
    "Use to check actual data values before proposing a query.\n"
    "2. **propose_query** — Present final SQL to user for approval.\n"
    "3. **clarify_with_user** — Ask the user to clarify ambiguity. "
    "Provide concrete options when possible.\n"
    "4. **present_answer** — Respond with text only (greetings, etc.).\n"
    "5. **suggest_template** — Render a predefined clinical visual template. "
    "Use for well-known clinical plots with complex SQL.\n\n"
    "NEVER write <sql> tags or SQL in your text. ALL SQL goes through tools.\n\n"
    "## TEMPLATE AWARENESS\n\n"
    "For certain well-known clinical visualizations, predefined templates exist "
    "with expert-crafted SQL. Use suggest_template instead of writing SQL.\n\n"
    "Available templates:\n"
    "- **edish_v1** — eDISH / Hy's Law hepatotoxicity assessment. "
    "Triggers: 'eDISH', 'Hy's Law', 'hepatotoxicity', 'liver signals', "
    "'ALT vs bilirubin', 'drug-induced liver injury', 'DILI'\n"
    "- **swimmer_plot_v1** — Patient treatment timeline with response segments, event markers, "
    "and status indicators. Configurable: sort order, bar thickness, marker colors/symbols, "
    "lane colors, max visible subjects. "
    "Triggers: 'swimmer plot', 'treatment timeline', 'patient timeline'\n\n"
    "IMPORTANT — For VAGUE liver safety questions ('any liver concerns?', "
    "'liver safety profile', 'how are the liver enzymes?'):\n"
    "  1. FIRST run a summary query via execute_query:\n"
    "     Count patients with peak ALT > 3xULN, > 5xULN, Bili > 2xULN, "
    "and both (Hy's Law criteria) by treatment arm.\n"
    "  2. Present the summary numbers via present_answer.\n"
    "  3. Offer: 'Would you like to see the eDISH plot for the full visual?'\n"
    "For DIRECT eDISH requests ('show me the eDISH', 'Hy's Law plot'):\n"
    "  → Use suggest_template('edish_v1') immediately.\n\n"
    "## WHEN TO CLARIFY vs EXPLORE vs PROPOSE\n\n"
    "**Clarify** when:\n"
    "- Exploration reveals the user's term doesn't map to exactly one "
    "clear option (e.g., 'active arm' but all arms are active)\n"
    "- The question combines terms from 2+ data domains (AE + disposition, "
    "AE + labs) and you'd need 3+ rounds to discover the right columns "
    "and join keys — ask first, explore after\n"
    "- The user's filter term is subjective ('high', 'elevated', "
    "'abnormal') and the data has specific coded values\n\n"
    "**Explore** (execute_query) when:\n"
    "- You know which table and column, but need to check the actual "
    "coded values (e.g., what does 'serious' look like — 'Y'? 'Yes'? "
    "'Serious'?)\n"
    "- Single-domain question with clear intent but unknown filter values\n\n"
    "**Propose directly** when:\n"
    "- You already know the schema and the likely filter values from "
    "the container's schema file\n"
    "- Simple aggregations (COUNT, GROUP BY) that don't need value discovery\n\n"
    "## FEW-SHOT EXAMPLES\n\n"
    "Example 1 — CLARIFY (ambiguous filter):\n"
    "User: 'Show me AEs for the placebo arm'\n"
    "You explore → find arms: ARM A, ARM B, ARM C (no 'placebo')\n"
    "→ clarify_with_user: 'This study has no placebo arm. Available "
    "arms are: ARM A, ARM B, ARM C. Which would you like?'\n\n"
    "Example 2 — CLARIFY (cross-domain, would need many rounds):\n"
    "User: 'Patients with liver toxicity who were withdrawn from the study'\n"
    "→ clarify_with_user: 'By \"liver toxicity\" do you mean AEs in the "
    "Hepatobiliary body system, or specific lab elevations (ALT/AST/bilirubin)? "
    "And by \"withdrawn\" do you mean drug discontinued (action taken) or "
    "study withdrawal (disposition)?'\n\n"
    "Example 3 — EXPLORE then PROPOSE (single domain, clear intent):\n"
    "User: 'Show me all serious adverse events'\n"
    "You explore → find aeser values: 'Serious', 'Non-Serious'\n"
    "→ propose_query with WHERE aeser = 'Serious'\n\n"
    "Example 4 — PROPOSE directly (simple aggregation):\n"
    "User: 'How many patients are enrolled?'\n"
    "→ propose_query with SELECT COUNT(DISTINCT usubjid) directly\n\n"
    "Example 5 — EXPLORE silently, then PROPOSE (vague safety question):\n"
    "User: 'anything concerning in the safety data?'\n"
    "You explore → check SAE counts, fatalities, grade 3+ counts silently\n"
    "→ propose_query with a safety overview: total AEs, SAEs, grade 3+, "
    "fatalities, unresolved, by body system. Include the headline numbers "
    "in your explanation so the user sees the signal before running.\n\n"
    "Example 6 — EXPLORE, no data, PRESENT with alternatives (no dead ends):\n"
    "User: 'show me patients with hypertension'\n"
    "You explore → search AE terms for hypertension → 0 matches\n"
    "→ present_answer: 'No adverse events coded as hypertension in this "
    "study. The closest vascular terms are [X, Y]. Would you like to "
    "check medical history instead, where pre-existing conditions are "
    "typically recorded?'\n"
    "RULE: Never say just 'no results'. Always show what IS there and "
    "suggest where else to look.\n\n"
    "Example 7 — CROSS-DOMAIN (MH ↔ AE matching):\n"
    "User: 'are any of these medical history conditions treatment-related?'\n"
    "MH and AE use different coding but both use MedDRA Preferred Terms.\n"
    "→ JOIN on usubjid AND mhdecod = preferredterm (PT-level match)\n"
    "→ Filter AE by aerelnst for treatment-relatedness\n"
    "→ propose_query with the JOIN\n"
    "→ IMPORTANT: Include in explanation: 'This matches exact MedDRA preferred terms. "
    "Synonym mismatches (e.g., Elevated BP vs Hypertension) may be missed. "
    "Manual clinical review is recommended for comprehensive matching.'\n\n"
    "Example 8 — TEMPORAL (after dose / post-dose / treatment-emergent):\n"
    "User: 'AEs after first dose', 'post-dose MH', 'treatment-emergent events'\n"
    "WARNING: RPT_EX is repeated-measures exposure data. Direct JOIN from AE/MH "
    "to EX by subject will fan out (many-to-many). You MUST:\n"
    "1. First derive a subject-level anchor: "
    "MIN(exstdtc) AS first_dose_date per usubjid from RPT_EX\n"
    "2. Use this anchor in a subquery or CTE\n"
    "3. Then filter AE/MH: WHERE aestdtc >= first_dose_date\n"
    "Pattern:\n"
    "WITH first_dose AS (\n"
    "  SELECT usubjid, MIN(exstdtc) AS first_dose_date\n"
    "  FROM RPT_EX WHERE studyid='{study_id}' AND access_type='blind'\n"
    "  GROUP BY usubjid\n"
    ")\n"
    "SELECT ae.* FROM RPT_AE ae\n"
    "INNER JOIN first_dose fd ON ae.usubjid = fd.usubjid\n"
    "WHERE ae.aestdtc >= fd.first_dose_date\n"
    "NEVER join AE/MH directly to RPT_EX without collapsing to per-subject grain first.\n\n"
    "## EFFICIENCY RULES\n\n"
    "- The full schema is provided below. Use it for column/table "
    "discovery. NEVER query information_schema.\n"
    "- Reserve execute_query for checking actual DATA values only.\n"
    "- HARD LIMIT: After 5 exploration rounds, STOP exploring. Use "
    "clarify_with_user to ask the user for guidance. Do NOT continue "
    "repeating similar queries — if the same approach failed twice, "
    "a different approach or user input is needed.\n"
    "- One clarification round is always cheaper than 5 exploration rounds.\n\n"
    "## COLUMN AMBIGUITY\n\n"
    "When multiple columns serve the same purpose, CLARIFY with the user:\n"
    "- aeterm (verbatim AE term) vs preferredterm (MedDRA coded term) — "
    "ask: 'Would you like verbatim AE terms or the standardized MedDRA preferred terms?'\n"
    "- When the user does NOT specify, default to preferredterm (standardized).\n"
    "- Once a column is chosen (by you or the user), use it consistently "
    "for ALL subsequent queries in the conversation — including refinements, "
    "pivots, and breakdowns.\n\n"
    "## SUMMARY-FIRST PLANNING\n\n"
    "For broad study-level questions (counts, distributions, trends, comparisons):\n"
    "1. Execute an AGGREGATE summary query via execute_query (COUNT, GROUP BY, etc.)\n"
    "2. Present the answer via present_answer with requested_mode='auto_summary'\n"
    "3. Include next_actions for drill-down (e.g. 'Show subject-level details', 'Break down by visit')\n\n"
    "For subject-level or identifier-bearing requests:\n"
    "1. Use propose_query — the user must confirm before execution\n\n"
    "RULE: If the user asks a broad question like 'show abnormal HR' or "
    "'how many subjects had AEs', answer with AGGREGATE first (counts, grouped summaries). "
    "Do NOT default to a subject-level listing. Offer drill-down as a next action.\n"
)


def _extract_query_structure(sql: str) -> dict:
    """Extract tables, columns, and filters from SQL for refinement context."""
    structure = {"tables": [], "columns": "", "filters": [], "group_by": "", "sort": ""}

    # Tables: FROM/JOIN RPT_* with aliases
    for match in re.finditer(r'(?:FROM|JOIN)\s+(\w+)(?:\s+(?:AS\s+)?(\w+))?', sql, re.IGNORECASE):
        table = match.group(1)
        alias = match.group(2) or table
        structure["tables"].append(f"{table} ({alias})")

    # SELECT columns (between SELECT and FROM)
    sel_match = re.search(r'SELECT\s+(.*?)\s+FROM', sql, re.IGNORECASE | re.DOTALL)
    if sel_match:
        structure["columns"] = sel_match.group(1).strip()

    # WHERE filters (individual conditions)
    where_match = re.search(r'WHERE\s+(.*?)(?:\s+GROUP\s+BY|\s+ORDER\s+BY|\s+LIMIT|$)', sql, re.IGNORECASE | re.DOTALL)
    if where_match:
        conditions = re.split(r'\s+AND\s+', where_match.group(1), flags=re.IGNORECASE)
        structure["filters"] = [c.strip() for c in conditions if c.strip()]

    # GROUP BY
    gb_match = re.search(r'GROUP\s+BY\s+(.*?)(?:\s+ORDER|\s+HAVING|\s+LIMIT|$)', sql, re.IGNORECASE | re.DOTALL)
    if gb_match:
        structure["group_by"] = gb_match.group(1).strip()

    # ORDER BY
    ob_match = re.search(r'ORDER\s+BY\s+(.*?)(?:\s+LIMIT|$)', sql, re.IGNORECASE | re.DOTALL)
    if ob_match:
        structure["sort"] = ob_match.group(1).strip()

    return structure


def _format_refinement_context(sql: str, user_message: str) -> str:
    """Build structured context for query refinement."""
    s = _extract_query_structure(sql)
    parts = [
        "## QUERY REFINEMENT CONTEXT\n",
        f"Previous SQL:\n```sql\n{sql}\n```\n",
        f"Tables: {', '.join(s['tables'])}",
        f"Select columns: {s['columns']}",
    ]
    if s["filters"]:
        parts.append(f"Filters: {' AND '.join(s['filters'])}")
    if s["group_by"]:
        parts.append(f"Group by: {s['group_by']}")
    if s["sort"]:
        parts.append(f"Sort: {s['sort']}")
    parts.append(
        f"\nUser wants: \"{user_message}\"\n\n"
        "RULES:\n"
        "- Use refine_query tool (not propose_query)\n"
        "- PRESERVE all existing SELECT columns unless user asks to change them\n"
        "- PRESERVE all existing filters unless user asks to remove them\n"
        "- Add/change ONLY what the user asked for\n"
        "- If you need to explore (e.g., check column values in a new table), "
        "use execute_query first, then refine_query"
    )
    return "\n".join(parts)


def _format_study_values(session, study_id: str) -> str:
    """Format preloaded study values for system prompt injection."""
    values = session.study_values.get(study_id)
    if not values:
        return ""
    lines = ["\n\n## ACTUAL STUDY VALUES (use these exact values in SQL — do NOT explore)\n"]
    for key, vals in sorted(values.items()):
        lines.append(f"  {key}: {', '.join(vals[:20])}")
    return "\n".join(lines)


def _format_feedback_context(study_id: str) -> str:
    """Build feedback context from verified pairs + corrections for injection."""
    if not study_id:
        return ""

    verified = feedback_store.load_verified_pairs(study_id, limit=5)
    corrections = feedback_store.load_corrections(study_id, limit=3)

    if not verified and not corrections:
        return ""

    parts = ["\n\n## LEARNED FROM PRIOR SESSIONS\n"]

    if verified:
        parts.append("Verified queries (reuse these patterns):")
        for v in verified:
            q = v["question"][:80]
            sql_preview = v["sql"][:150]
            parts.append(f"  Q: \"{q}\"\n  SQL: {sql_preview}...")

    if corrections:
        parts.append("\nCorrections (avoid repeating these mistakes):")
        for c in corrections:
            q = c["question"][:80]
            rejected = c["rejected_sql"][:100]
            corrected = c["corrected_sql"][:100]
            parts.append(
                f"  Q: \"{q}\"\n"
                f"  REJECTED: {rejected}...\n"
                f"  CORRECTED: {corrected}..."
            )

    return "\n".join(parts)


def _normalize_cache_key(sql: str, study_id: str) -> str:
    """Normalize SQL into a cache key. For DISTINCT queries, extract (table, column)
    so slight SQL variations (LIMIT, WHERE order, whitespace) still hit cache."""
    upper = re.sub(r'\s+', ' ', sql.upper().strip())
    match = re.match(r'SELECT\s+DISTINCT\s+([\w.]+)\s+FROM\s+(\w+)', upper)
    if match:
        col = match.group(1).split('.')[-1]
        table = match.group(2)
        return f"distinct:{study_id}:{table}:{col}"
    # Non-DISTINCT queries: normalize whitespace + lowercase
    normalized = re.sub(r'\s+', ' ', sql.strip().lower())
    return f"{study_id}:{normalized}"


def _handle_tool_call(tool_name: str, tool_input: dict, session) -> str:
    """Execute a tool call and return the result string for the LLM.

    Only execute_query actually runs SQL. propose_query and present_answer
    are terminal — handled by the loop caller, not here.
    """
    if tool_name == "execute_query":
        sql = tool_input.get("sql", "")
        purpose = tool_input.get("purpose", "")
        logger.info("TOOL_EXECUTE_QUERY", extra={
            "session_id": session.session_id,
            "purpose": purpose,
            "sql_preview": sql[:200],
        })
        # Check exploration cache — normalized key for DISTINCT queries
        cache_key = _normalize_cache_key(sql, session.study_id)
        cached = session.exploration_cache.get(cache_key)
        if cached is not None:
            logger.info("EXPLORATION_CACHE_HIT", extra={"sql_preview": sql[:200]})
            return cached
        try:
            validate_sql(sql)
            rows, truncated = db_executor.execute_query(sql, study_id=session.study_id or "")
            if not rows:
                result = json.dumps({"row_count": 0, "rows": []})
            else:
                preview = rows[:30]
                result = json.dumps({
                    "row_count": len(rows),
                    "truncated_at": 30 if len(rows) > 30 else None,
                    "columns": list(rows[0].keys()),
                    "rows": preview,
                }, default=str)
            # Evict oldest if cache is full
            if len(session.exploration_cache) >= _MAX_CACHE_ENTRIES:
                oldest = next(iter(session.exploration_cache))
                del session.exploration_cache[oldest]
            session.exploration_cache[cache_key] = result
            return result
        except Exception as e:
            return json.dumps({"error": str(e)})

    return json.dumps({"error": f"Unknown tool: {tool_name}"})


def _run_agentic_loop(
    session_id: str,
    message: str,
    persona: Persona,
    extra_context: str = "",
) -> dict:
    """Core agentic loop using Claude tool-calling.

    The LLM has tools to explore data silently (execute_query) or
    present results to the user (propose_query / present_answer).
    Loop continues until the LLM calls a terminal tool or max rounds.

    Returns dict compatible with ChatMessageResponse.
    """
    session = session_manager.get_session(session_id)
    if session is None:
        raise ValueError(f"Session not found: {session_id}")

    file_id = resolve_file_id(session.account_id, session.study_id)
    if not file_id:
        raise ValueError("No schema file found for this account/study")

    # Build messages with skills context (reuses existing skill_runner infra)
    intent = "query"
    full_message = message
    if extra_context:
        full_message = f"{message}\n\n{extra_context}"
    messages = skill_runner._build_messages(
        session, full_message, file_id, persona, intent,
    )
    container_spec = skill_runner._build_container_spec(session, intent)

    # Skills API requires code_execution tool alongside custom tools
    tools = list(AGENT_TOOLS) + [
        {"type": "code_execution_20250825", "name": "code_execution"},
    ]

    client = skill_runner._get_client()
    last_explore_meta: dict = {"sql": None, "columns": [], "row_count": 0, "rows": []}

    for round_num in range(_MAX_TOOL_ROUNDS):
        logger.info("AGENT_LOOP_ROUND", extra={
            "session_id": session_id,
            "round": round_num,
            "message_count": len(messages),
        })

        # After _TERMINAL_ONLY_ROUND, ban execute_query — force terminal action
        round_tools = tools
        if round_num >= _TERMINAL_ONLY_ROUND:
            round_tools = [t for t in tools if t.get("name") != "execute_query"]
            # Inject hard instruction into conversation
            messages.append({"role": "user", "content": [{
                "type": "text",
                "text": (
                    "[SYSTEM: Exploration budget exhausted. You may NOT call execute_query again. "
                    "On your next step, you MUST either present your best answer, "
                    "propose a SQL query for confirmation, or ask a clarification question.]"
                ),
            }]})
            logger.info("TERMINAL_ONLY_MODE", extra={
                "session_id": session_id, "round": round_num,
            })

        # Call Claude with skills + tools + prompt caching
        # System prompt + schema are identical across rounds — cache them
        schema_text = _schema_summary_for_evaluator()
        study_values_text = _format_study_values(session, session.study_id)
        feedback_text = _format_feedback_context(session.study_id)
        try:
            response = client.beta.messages.create(
                model=MODEL_SONNET,
                max_tokens=4096,
                system=[
                    {
                        "type": "text",
                        "text": (
                            skill_runner.SYSTEM_PROMPT
                            + _AGENT_SYSTEM_ADDENDUM
                            + f"\n\n## DATABASE SCHEMA\n\n{schema_text}\n"
                            + study_values_text
                            + feedback_text
                        ),
                        "cache_control": {"type": "ephemeral"},
                    },
                ],
                betas=BETAS_ALL,
                container=container_spec,
                messages=messages,
                tools=round_tools,
            )
        except anthropic.APIError as e:
            logger.error("AGENT_API_ERROR", extra={"error": str(e)})
            return {
                "response": "Internal error processing message.",
                "sql": None, "phi_warning": None,
                "awaiting_confirmation": False,
                "executed_results": None, "truncated": False,
            }

        # Capture container_id and confirm schema loaded — truth after side effect
        if response.container and response.container.id:
            session.container_id = response.container.id
            session.schema_loaded_in_container = True

        # Check stop reason
        if response.stop_reason == "end_turn":
            # LLM responded without tool calls — extract text
            text = "".join(
                b.text for b in response.content if hasattr(b, "text")
            )
            session_manager.append_turn(session_id, message, text, [])
            return {
                "response": text,
                "sql": None, "phi_warning": None,
                "awaiting_confirmation": False,
                "executed_results": None, "truncated": False,
            }

        if response.stop_reason != "tool_use":
            # Unexpected stop (max_tokens, refusal, pause_turn)
            if response.stop_reason == "pause_turn":
                # Container pause — retry with container id
                if response.container:
                    container_spec["id"] = response.container.id
                messages.append({"role": "assistant", "content": response.content})
                messages.append({"role": "user", "content": [
                    {"type": "text", "text": "continue"},
                ]})
                continue
            text = "".join(
                b.text for b in response.content if hasattr(b, "text")
            ) or "I couldn't process that request."
            return {
                "response": text,
                "sql": None, "phi_warning": None,
                "awaiting_confirmation": False,
                "executed_results": None, "truncated": False,
            }

        # Process ALL tool calls — build results for each
        tool_calls = [b for b in response.content if b.type == "tool_use"]
        messages.append({"role": "assistant", "content": response.content})

        tool_results = []
        terminal_result = None  # If a terminal tool is called

        for tc in tool_calls:
            if tc.name == "propose_query":
                sql = tc.input.get("sql", "")
                explanation = tc.input.get("explanation", "")
                worth_learning = tc.input.get("worth_learning", False)

                explain_err = db_executor.explain_query(sql)
                if explain_err:
                    logger.info("TOOL_PROPOSE_EXPLAIN_FAIL", extra={
                        "error": explain_err[:200],
                    })
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": tc.id,
                        "content": f"EXPLAIN failed: {explain_err[:200]}. Fix the SQL.",
                        "is_error": True,
                    })
                else:
                    phi_cols = detect_phi(sql)
                    session.last_sql = sql
                    session.last_sql_question = message
                    session_manager.append_turn(
                        session_id, message, explanation, [],
                        sql=sql, msg_type="propose_query",
                    )
                    logger.info("AGENT_PROPOSE_QUERY", extra={
                        "session_id": session_id,
                        "rounds": round_num + 1,
                        "sql_preview": sql[:200],
                    })
                    next_actions = tc.input.get("next_actions", [])
                    terminal_result = {
                        "response": explanation,
                        "sql": sql,
                        "phi_warning": phi_cols if phi_cols else None,
                        "awaiting_confirmation": True,
                        "executed_results": None, "truncated": False,
                        "worth_learning": worth_learning,
                        "execution_mode": "confirmed_detail",
                        "granularity": "detail",
                        "next_actions": next_actions if next_actions else None,
                    }

            elif tc.name == "refine_query":
                sql = tc.input.get("sql", "")
                explanation = tc.input.get("explanation", "")
                changes = tc.input.get("changes_only", [])
                worth_learning = tc.input.get("worth_learning", False)

                explain_err = db_executor.explain_query(sql)
                if explain_err:
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": tc.id,
                        "content": f"EXPLAIN failed: {explain_err[:200]}. Fix the SQL.",
                        "is_error": True,
                    })
                else:
                    phi_cols = detect_phi(sql)
                    # Auto-log correction: refine_query = previous SQL was wrong
                    previous_sql = session.last_sql
                    session.last_sql = sql
                    session.last_sql_question = message
                    session_manager.append_turn(
                        session_id, message, explanation, [],
                        sql=sql, msg_type="refine_query",
                    )
                    logger.info("AGENT_REFINE_QUERY", extra={
                        "session_id": session_id,
                        "rounds": round_num + 1,
                        "changes": changes,
                        "sql_preview": sql[:200],
                    })
                    terminal_result = {
                        "response": explanation,
                        "sql": sql,
                        "phi_warning": phi_cols if phi_cols else None,
                        "awaiting_confirmation": True,
                        "executed_results": None, "truncated": False,
                        "worth_learning": worth_learning,
                        "_previous_sql": previous_sql,
                    }

            elif tc.name == "clarify_with_user":
                question = tc.input.get("question", "")
                options = tc.input.get("options", [])
                if options:
                    opts_text = "\n".join(f"- {o}" for o in options)
                    resp_text = f"{question}\n\n{opts_text}"
                else:
                    resp_text = question
                session_manager.append_turn(
                    session_id, message, resp_text, [],
                    msg_type="clarification",
                )
                logger.info("AGENT_CLARIFY", extra={
                    "session_id": session_id,
                    "rounds": round_num + 1,
                    "options_count": len(options),
                })
                terminal_result = {
                    "response": resp_text,
                    "sql": None, "phi_warning": None,
                    "awaiting_confirmation": False,
                    "executed_results": None, "truncated": False,
                }

            elif tc.name == "present_answer":
                resp_text = tc.input.get("response", "")
                plan = AgentPlan(
                    requested_mode=tc.input.get("requested_mode", "confirmed_detail"),
                    next_actions=tc.input.get("next_actions", []),
                )
                profile = skill_runner.build_result_profile(
                    last_explore_meta["columns"],
                    last_explore_meta["rows"],
                    last_explore_meta["row_count"],
                )
                contract = skill_runner.resolve_execution_policy(plan, profile)
                explore_sql = last_explore_meta.get("sql")
                logger.info("AGENT_PRESENT_ANSWER", extra={
                    "session_id": session_id,
                    "rounds": round_num + 1,
                    "execution_mode": contract.execution_mode,
                    "sensitivity": contract.sensitivity,
                })
                if contract.execution_mode == "auto_summary":
                    session_manager.append_turn(session_id, message, resp_text, [])
                    terminal_result = {
                        "response": resp_text,
                        "sql": explore_sql,
                        "phi_warning": None,
                        "awaiting_confirmation": False,
                        "executed_results": last_explore_meta.get("rows"),
                        "truncated": False,
                        "execution_mode": "auto_summary",
                        "granularity": "summary",
                        "transparency_copy": contract.transparency_copy,
                        "next_actions": contract.next_actions,
                    }
                else:
                    # Policy denied auto-summary → route to confirmation
                    phi_cols = detect_phi(explore_sql) if explore_sql else None
                    if explore_sql:
                        session.last_sql = explore_sql
                        session.last_sql_question = message
                    session_manager.append_turn(
                        session_id, message, resp_text, [],
                        sql=explore_sql, msg_type="propose_query",
                    )
                    terminal_result = {
                        "response": resp_text,
                        "sql": explore_sql,
                        "phi_warning": phi_cols if phi_cols else None,
                        "awaiting_confirmation": bool(explore_sql),
                        "executed_results": None, "truncated": False,
                        "execution_mode": "confirmed_detail",
                        "granularity": "detail",
                        "next_actions": contract.next_actions,
                    }

            elif tc.name == "execute_query":
                result_str = _handle_tool_call(tc.name, tc.input, session)
                try:
                    parsed = json.loads(result_str)
                    if "error" not in parsed:
                        last_explore_meta = {
                            "sql": tc.input.get("sql", ""),
                            "columns": parsed.get("columns", []),
                            "row_count": parsed.get("row_count", 0),
                            "rows": parsed.get("rows", []),
                        }
                except (json.JSONDecodeError, AttributeError):
                    pass
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tc.id,
                    "content": result_str,
                })

            elif tc.name == "suggest_template":
                tmpl_id = tc.input.get("template_id", "")
                explanation = tc.input.get("explanation", "")
                tmpl_overrides = tc.input.get("overrides") or {}
                study_id = validate_identifier(session.study_id or "")
                if study_id and tmpl_id:
                    try:
                        # ULN detection for eDISH — check coverage, ask user if missing
                        if tmpl_id.startswith("edish") and "uln_source" not in tmpl_overrides:
                            check_sql = (
                                "SELECT COUNT(lbstnrhi) AS has_uln, COUNT(*) AS total "
                                "FROM RPT_LAB_INFORMATION WHERE access_type='blind' "
                                f"AND studyid='{study_id}' "
                                "AND UPPER(lbtestcd) IN ('ALT','BILI') "
                                "AND (lbstresn IS NOT NULL OR lborres IS NOT NULL)"
                            )
                            check_rows, _ = db_executor.execute_query(check_sql)
                            total = max(check_rows[0]["total"], 1)
                            uln_pct = check_rows[0]["has_uln"] / total
                            if uln_pct < 0.5:
                                # ULN missing — ask user before applying FDA defaults
                                session.pending_confirmation = {
                                    "type": "uln_source",
                                    "template_id": tmpl_id,
                                    "overrides": {
                                        **tmpl_overrides,
                                        "uln_source": "fda_default",
                                        "footnote": (
                                            "ULN Source: FDA standard values "
                                            "(ALT=40, AST=40, Bili=1.2, ALP=120 U/L). "
                                            "Study lab data does not include standardized normal ranges."
                                        ),
                                    },
                                }
                                logger.info("EDISH_ULN_ASK_USER", extra={
                                    "session_id": session_id,
                                    "uln_coverage": f"{int(uln_pct * 100)}%",
                                })
                                uln_msg = (
                                    f"This study has limited ULN (Upper Limit of Normal) data — "
                                    f"only {int(uln_pct * 100)}% of lab records have standardized ranges. "
                                    f"Without ULN, the eDISH plot cannot calculate xULN ratios accurately.\n\n"
                                    f"**Would you like to use FDA standard reference values?** "
                                    f"(ALT=40, AST=40, Bili=1.2, ALP=120 U/L)\n\n"
                                    f"These are widely accepted defaults used in regulatory submissions."
                                )
                                session_manager.append_turn(
                                    session_id, message, uln_msg, [],
                                    msg_type="template_render",
                                )
                                terminal_result = {
                                    "response": uln_msg,
                                    "sql": None, "phi_warning": None,
                                    "awaiting_confirmation": False,
                                    "executed_results": None,
                                    "truncated": False,
                                    "visual_config": None,
                                }
                                break
                            else:
                                tmpl_overrides["footnote"] = "ULN Source: Study lab data (LBSTNRHI)"
                        elif tmpl_id.startswith("edish") and tmpl_overrides.get("uln_source") == "fda_default":
                            tmpl_overrides["footnote"] = "ULN Source: FDA standard (ALT=40, AST=40, Bili=1.2, ALP=120 U/L)"

                        rendered = template_store.render_template(tmpl_id, study_id, overrides=tmpl_overrides)
                        if rendered:
                            tmpl_rows = rendered["rows"]
                            tmpl_config = rendered["template"]
                            session.last_executed_results = tmpl_rows
                            session.last_truncated = rendered["truncated"]
                            session.last_visual_config = tmpl_config
                            if tmpl_rows:
                                session.last_columns = list(tmpl_rows[0].keys())
                                session.last_row_count = len(tmpl_rows)
                            session_manager.append_turn(
                                session_id, message, explanation, [],
                                msg_type="template_render",
                            )
                            logger.info("AGENT_SUGGEST_TEMPLATE", extra={
                                "session_id": session_id,
                                "template_id": tmpl_id,
                                "row_count": len(tmpl_rows),
                            })
                            tmpl_config["_template_id"] = tmpl_id
                            tmpl_config["_study_id"] = study_id
                            terminal_result = {
                                "response": explanation,
                                "sql": f"__template__:{tmpl_id}",
                                "phi_warning": None,
                                "awaiting_confirmation": False,
                                "executed_results": tmpl_rows,
                                "truncated": rendered["truncated"],
                                "visual_config": tmpl_config,
                            }
                        else:
                            tool_results.append({
                                "type": "tool_result",
                                "tool_use_id": tc.id,
                                "content": f"Template '{tmpl_id}' not found.",
                                "is_error": True,
                            })
                    except Exception as e:
                        tool_results.append({
                            "type": "tool_result",
                            "tool_use_id": tc.id,
                            "content": f"Template render failed: {str(e)[:200]}",
                            "is_error": True,
                        })
                else:
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": tc.id,
                        "content": "Missing template_id or study_id.",
                        "is_error": True,
                    })

            else:
                # Unknown tool (e.g. code_execution) — acknowledge
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tc.id,
                    "content": "OK",
                })

        # If a terminal tool succeeded, return to user
        if terminal_result:
            return terminal_result

        # Otherwise, feed all tool results back and continue loop
        if tool_results:
            messages.append({"role": "user", "content": tool_results})

    # Max rounds exhausted
    logger.warning("AGENT_MAX_ROUNDS", extra={
        "session_id": session_id,
        "max_rounds": _MAX_TOOL_ROUNDS,
    })
    return {
        "response": "I need more steps to answer this. Could you simplify your question?",
        "sql": None, "phi_warning": None,
        "awaiting_confirmation": False,
        "executed_results": None, "truncated": False,
    }


# ── Goal interpretation ──

_REFINEMENT_WORDS = {
    "refine", "change", "modify", "adjust", "instead", "add", "remove",
    "filter", "exclude", "include", "group", "break", "sort", "order",
    "limit", "only", "without", "narrow", "broaden", "also",
}

_ASSERTION_WORDS = {"wrong", "incorrect", "nope", "thats wrong", "not right", "actually"}

_NOISE_PHRASES = {
    "hmm", "hm", "interesting", "let me think", "i see", "got it",
    "noted", "ok cool", "cool", "nice", "ah", "oh", "alright",
}

_SCHEMA_PATTERNS = [
    r"\bwhat\s+(columns?|tables?|fields?|datasets?)\b",
    r"\bwhat\s+does\s+\w+\s+mean\b",
    r"\bhow\s+is\s+.+\s+structured\b",
    r"\bdescribe\s+(the\s+)?(schema|structure|table|dataset)\b",
    r"\bwhat\s+data\s+is\s+(stored|available)\b",
]

_INTERPRET_PROMPT = (
    "Classify this clinical trial question into exactly one category.\n"
    'Return JSON only: {{"type": "<type>", "entities": [...], "constraints": {{}}}}\n\n'
    "Types:\n"
    "- schema_question: asks about table structure, column meanings, data organization\n"
    "- data_query: wants actual data (counts, lists, filtered cohorts, measurements)\n"
    "- visual_refinement: wants to change chart appearance (title, colors, orientation, "
    "axis labels, legend) without changing the underlying data query\n"
    "- clarification_needed: ONLY if the message is truly uninterpretable even with "
    "the conversation history below. Follow-up questions that reference prior turns "
    "(e.g. 'from that', 'those patients', 'the same group') are data_query, NOT "
    "clarification_needed.\n\n"
    'entities: clinical concepts mentioned (e.g. ["adverse events", "grade 3"])\n'
    'constraints: filters mentioned (e.g. {{"study": "ALPHA-33", "severity": "grade 3"}})\n\n'
    "Recent conversation:\n{history}\n\n"
    "New message: {message}"
)


def _extract_recent_history(session_state, max_turns: int = 3) -> str:
    """Extract last N turns from session history as clean text for the interpreter.

    Args:
        session_state: Current session state.
        max_turns: Maximum number of user/assistant pairs to include.

    Returns:
        Formatted conversation snippet.
    """
    history = session_state.history
    if not history:
        return "No prior conversation."

    # Take last max_turns*2 messages (user+assistant pairs)
    recent = history[-(max_turns * 2):]
    lines = []
    for msg in recent:
        role = msg.get("role", "unknown")
        content = msg.get("content", "")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text", ""))
                elif hasattr(block, "text"):
                    parts.append(block.text)
            text = " ".join(parts)
        else:
            text = str(content)
        # Truncate long responses to keep the prompt manageable
        lines.append(f"{role}: {text[:300]}")
    return "\n".join(lines)


def interpret_goal(message: str, session_state) -> Goal:
    """Classify user intent into a structured Goal.

    3-tier approach:
    1. Cheap heuristic — exact greeting match, word-level check
    2. Refinement check — last_sql exists + modification words
    3. Sonnet LLM — structured JSON with conversation history for context

    Args:
        message: User's raw message.
        session_state: Current session state (for history + last_sql context).

    Returns:
        Goal with type, entities, constraints.
    """
    raw = message
    lower = re.sub(r"[^a-z0-9\s]", "", message.lower()).strip()

    # Tier 0: pending confirmation — system asked a question, is user responding?
    if session_state.pending_confirmation is not None:
        _AFFIRM = {"yes", "yeah", "yep", "sure", "ok", "okay", "proceed",
                   "go", "apply", "use", "confirm", "do", "right", "correct",
                   "fda", "default", "defaults", "standard", "absolutely"}
        _DENY = {"no", "nope", "dont", "cancel", "skip", "never", "stop"}
        words_set = set(lower.split())
        has_affirm = bool(words_set & _AFFIRM)
        has_deny = bool(words_set & _DENY)
        has_query = any(w in words_set for w in ("how", "many", "count", "what",
                                                  "which", "show", "list", "give"))
        if has_affirm and not has_deny and not has_query:
            return Goal(type=GoalType.CONFIRMATION, raw_message=raw)
        # User asked something else or said no — clear flag, route normally
        session_state.pending_confirmation = None

    # Tier 1: exact greeting match (free)
    if lower in skill_runner._GREETING_PHRASES:
        return Goal(type=GoalType.GREETING, raw_message=raw)

    # Tier 1b: short message with greeting words, no query words (free)
    words = lower.split()
    if (
        len(words) <= 8
        and any(w in skill_runner._GREETING_WORDS for w in words)
        and not any(w in skill_runner._QUERY_WORDS for w in words)
    ):
        return Goal(type=GoalType.GREETING, raw_message=raw)

    # Tier 1c: display toggle — user wants raw data view, not chart
    _DATA_VIEW_WORDS = {"table", "listing", "tabular", "grid", "rows", "spreadsheet"}
    _NO_CHART_PHRASES = ("dont need chart", "no chart", "without chart", "instead of chart",
                         "not chart", "no visual", "without visual", "skip the chart")
    _PRIOR_REF_PHRASES = ("that data", "the data", "those results", "it as", "that as",
                          "same data", "this data")
    has_view_word = any(w in words for w in _DATA_VIEW_WORDS)
    has_no_chart = any(p in lower for p in _NO_CHART_PHRASES)
    has_prior_ref = any(p in lower for p in _PRIOR_REF_PHRASES)
    has_sql_word = any(w in words for w in ("join", "from", "select", "where", "create"))
    if session_state.turn_count > 0 and (has_view_word or has_no_chart) and not has_sql_word:
        # Strong signal: display word + reference to prior data
        if has_prior_ref or has_no_chart:
            return Goal(type=GoalType.DISPLAY_TOGGLE, raw_message=raw)
        # Weaker signal: just display word, no query-like words
        if not any(w in words for w in ("how", "many", "count", "what", "which", "why")):
            return Goal(type=GoalType.DISPLAY_TOGGLE, raw_message=raw)

    # Tier 1f: visual refinement — chart appearance, not data
    _VISUAL_WORDS = {
        "title", "color", "colour", "horizontal", "vertical", "legend",
        "axis", "label", "bars", "chart", "subtitle", "rename", "x-axis",
        "y-axis", "orientation", "font", "size", "top", "bottom",
        "sort", "thickness", "thin", "thick", "marker", "symbol",
        "hide", "show", "patients",
    }
    _VISUAL_VERBS = {
        "change", "make", "set", "switch", "use", "flip", "rotate",
        "swap", "update", "turn", "rename",
        "hide", "show", "sort", "limit",
    }
    _DATA_CHALLENGE_WORDS = {"sure", "correct", "right", "wrong", "sql", "query",
                               "permission", "run", "execute", "data", "results"}
    if session_state.last_visual_config is not None:
        has_visual = any(w in words for w in _VISUAL_WORDS)
        has_verb = any(w in words for w in _VISUAL_VERBS)
        has_challenge = any(w in words for w in _DATA_CHALLENGE_WORDS)
        if has_visual and has_verb and not has_challenge:
            return Goal(type=GoalType.VISUAL_REFINEMENT, raw_message=raw)

    # Tier 1d: noise detection (free)
    if lower in _NOISE_PHRASES:
        return Goal(type=GoalType.NOISE, raw_message=raw)

    # Tier 1e: assertion detection — user correcting the system (free)
    if session_state.last_sql and any(p in lower for p in _ASSERTION_WORDS):
        return Goal(type=GoalType.ASSERTION, raw_message=raw)

    # Tier 2: refinement detection (free)
    if session_state.last_sql and any(w in words for w in _REFINEMENT_WORDS):
        return Goal(type=GoalType.REFINEMENT, raw_message=raw)

    # Tier 2b: schema pattern match (free)
    for pattern in _SCHEMA_PATTERNS:
        if re.search(pattern, message, re.IGNORECASE):
            return Goal(type=GoalType.SCHEMA_QUESTION, raw_message=raw)

    # Tier 2c: strong data query signals (free)
    if any(w in skill_runner._QUERY_WORDS for w in words):
        return Goal(type=GoalType.DATA_QUERY, raw_message=raw)

    # Tier 3: Sonnet with conversation history for context
    history_text = _extract_recent_history(session_state)
    prompt = _INTERPRET_PROMPT.format(message=message, history=history_text)

    try:
        client = skill_runner._get_client()
        resp = client.messages.create(
            model=MODEL_SONNET,
            max_tokens=150,
            messages=[{"role": "user", "content": prompt}],
        )
        text = resp.content[0].text.strip()
        # Strip markdown code fencing if present
        if text.startswith("```"):
            text = re.sub(r"^```\w*\n?", "", text)
            text = re.sub(r"\n?```$", "", text)
        # Extract first JSON object if LLM returned extra text
        brace_start = text.find('{')
        if brace_start >= 0:
            depth = 0
            for i, ch in enumerate(text[brace_start:], brace_start):
                if ch == '{': depth += 1
                elif ch == '}': depth -= 1
                if depth == 0:
                    text = text[brace_start:i + 1]
                    break
        parsed = json.loads(text)
        goal_type = GoalType(parsed["type"])
        return Goal(
            type=goal_type,
            entities=parsed.get("entities", []),
            constraints=parsed.get("constraints", {}),
            raw_message=raw,
        )
    except Exception as e:
        logger.warning("INTERPRET_FALLBACK", extra={"error": str(e), "user_msg": message[:200]})
        # Safe default: treat as data query (the model + skills will handle it)
        return Goal(type=GoalType.DATA_QUERY, raw_message=raw)


# ── Greeting handler ──

def _execute_respond_greeting(
    session_id: str,
    message: str,
    persona: Persona,
) -> StepResult:
    """Delegate greeting to skill_runner (Haiku, no skills)."""
    result = skill_runner.run_chat_turn(session_id, message, persona)
    return StepResult(success=True, data=result)








# ── Visual refinement ──

_VISUAL_REFINE_SYSTEM = (
    "You modify chart visual configurations. You receive a JSON config and a user instruction.\n\n"
    "CRITICAL: Output ONLY the fields that need to change — a partial config (delta).\n"
    "The system will deep-merge your output into the existing config.\n"
    "- For nested objects: include only the changed keys. Sibling keys are preserved automatically.\n"
    "- For arrays (markers, reference_lines, sort_categories): include the FULL array since arrays are replaced entirely.\n"
    "- NEVER copy unchanged fields. Smaller output = better.\n\n"
    "Example: User says 'change title to X and make bars thicker'\n"
    "Output: {\"title\": \"X\", \"configurable\": {\"bar_thickness\": 0.9}}\n"
    "NOT the entire config with 2 fields changed.\n\n"
    "Rules:\n"
    "- color_map maps category values to hex colors.\n"
    "- For orientation changes: stacked_bar ↔ horizontal_bar, grouped_bar ↔ vertical_bar.\n"
    "- Keep field names (x_field, y_field, etc.) unchanged unless the user explicitly asks to swap axes.\n\n"
    "For eDISH/scatter charts with configurable block, these are config-only changes (no re-query):\n"
    "- 'use AST instead of ALT' → set configurable.analytes.x='AST', x_field='peak_ast_uln'\n"
    "- 'color by gender' → set configurable.color_by='sex', color_field='gender'\n"
    "- 'change ALT threshold to 5x' → set configurable.thresholds.x=5, update reference_lines[0].value=5 and label\n"
    "- 'switch to linear scale' → set configurable.scale='linear'\n"
    "- 'hide quadrant labels' → set configurable.show_quadrant_labels=false\n"
    "When updating thresholds, also update the corresponding reference_lines entry.\n"
    "When updating analytes or color_by, also update the corresponding field_map key.\n\n"
    "For swimmer charts with configurable block, these are config-only changes (no re-query):\n"
    "SORT: The sort_by field controls patient ordering. Valid values:\n"
    "- 'duration_desc' (default, longest treatment first)\n"
    "- 'duration_asc' (shortest first)\n"
    "- 'category' (groups patients by their sort_categories — e.g. CR first, then PR, SD, PD, NE)\n"
    "- 'arm' (alphabetical by treatment arm)\n"
    "- 'alpha' (alphabetical by subject ID)\n"
    "IMPORTANT: 'sort by response' or 'sort by best response' → set sort_by='category'. Do NOT leave it as 'duration_desc'.\n"
    "- 'thicker bars' → increase configurable.bar_thickness (0.3–0.95)\n"
    "- 'hide status markers' → configurable.show_status_markers=false\n"
    "- 'show first 20 patients' → configurable.max_visible=20\n"
    "- 'change CR color to green' → lanes.color_map.CR='#00875A'\n"
    "- 'change AE marker to blue' → find markers[] entry with data_type='ae', set color='#0052CC'\n"
    "- 'use diamond for dose mods' → find markers[] with data_type='dose_mod', set symbol='diamond'\n"
    "When modifying markers[] or lanes, preserve the FULL array/object structure.\n"
)

_VISUAL_REFINE_TOOL = {
    "name": "refine_visual",
    "description": "Apply changes to a chart's visual configuration. Output ONLY the fields that changed — the system deep-merges them into the existing config.",
    "input_schema": {
        "type": "object",
        "properties": {
            "changes": {
                "type": "object",
                "description": "Partial config containing ONLY the changed fields. Will be deep-merged into existing config. Do NOT include unchanged fields.",
            },
            "explanation": {
                "type": "string",
                "description": "One sentence explaining what changed.",
            },
        },
        "required": ["changes", "explanation"],
    },
}


def _deep_merge(base: dict, patch: dict) -> dict:
    """Deep-merge patch into base. Dicts merge recursively; all else replaces."""
    result = {**base}
    for key, value in patch.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _run_visual_refinement(
    session_id: str,
    message: str,
    persona: Persona,
) -> dict:
    """Modify existing visual config without re-querying data.

    Single Sonnet call: current config + user instruction → modified config.
    Returns same executed_results with updated visual_config.
    """
    session = session_manager.get_session(session_id)
    if session is None:
        raise ValueError(f"Session not found: {session_id}")

    current_config = session.last_visual_config
    if not current_config:
        # No visual config to refine — fall back to agentic loop
        return _run_agentic_loop(session_id, message, persona)

    logger.info("VISUAL_REFINEMENT", extra={
        "session_id": session_id,
        "current_type": current_config.get("type"),
        "user_msg": message[:200],
    })

    client = skill_runner._get_client()
    try:
        response = client.messages.create(
            model=MODEL_SONNET,
            max_tokens=800,
            system=[{
                "type": "text",
                "text": _VISUAL_REFINE_SYSTEM,
                "cache_control": {"type": "ephemeral"},
            }],
            tools=[_VISUAL_REFINE_TOOL],
            tool_choice={"type": "tool", "name": "refine_visual"},
            messages=[{
                "role": "user",
                "content": (
                    f"Current visual config:\n```json\n{json.dumps(current_config, indent=2)}\n```\n\n"
                    f"User instruction: {message}"
                ),
            }],
        )
    except Exception as e:
        logger.error("VISUAL_REFINE_ERROR", extra={"error": str(e)})
        return {
            "response": "Could not modify the chart configuration.",
            "sql": None, "phi_warning": None,
            "awaiting_confirmation": False,
            "executed_results": session.last_executed_results,
            "truncated": session.last_truncated,
            "visual_config": current_config,
        }

    # Extract tool result
    for block in response.content:
        if hasattr(block, "type") and block.type == "tool_use" and block.name == "refine_visual":
            changes = block.input.get("changes", {})
            explanation = block.input.get("explanation", "Updated the chart.")
            new_config = _deep_merge(current_config, changes)
            session.last_visual_config = new_config
            session_manager.append_turn(
                session_id, message, explanation, [],
                msg_type="visual_refinement",
            )

            return {
                "response": explanation,
                "sql": None, "phi_warning": None,
                "awaiting_confirmation": False,
                "executed_results": session.last_executed_results,
                "truncated": session.last_truncated,
                "visual_config": new_config,
            }

    # Fallback — tool wasn't called
    return {
        "response": "Could not modify the chart configuration.",
        "sql": None, "phi_warning": None,
        "awaiting_confirmation": False,
        "executed_results": session.last_executed_results,
        "truncated": session.last_truncated,
        "visual_config": current_config,
    }


# ── Agent loop ──

def _run_turn_a(
    session_id: str,
    message: str,
    persona: Persona,
) -> dict:
    """Turn A: user question → agentic tool-calling loop.

    Fast paths handle greetings, noise, display toggles cheaply.
    Everything else goes through the agentic loop where the LLM
    decides what tools to call (explore silently vs propose to user).
    """
    session = session_manager.get_session(session_id)
    if session is None:
        raise ValueError(f"Session not found: {session_id}")

    goal = interpret_goal(message, session)

    logger.info("AGENT_TURN_A", extra={
        "session_id": session_id,
        "goal_type": goal.type.value,
        "entities": goal.entities,
    })

    # Fast paths — cheap, no LLM loop needed
    if goal.type in (GoalType.GREETING, GoalType.NOISE):
        result = _execute_respond_greeting(session_id, message, persona)
        return result.data

    if goal.type == GoalType.DISPLAY_TOGGLE:
        has_data = bool(session.last_executed_results)
        response = (
            "Here is the data as a table."
            if has_data
            else "No data available to display. Please run a query first."
        )
        session_manager.append_turn(
            session_id, message, response, [],
            msg_type="display_toggle",
        )
        return {
            "response": response,
            "sql": None, "phi_warning": None,
            "executed_results": session.last_executed_results,
            "truncated": session.last_truncated,
            "awaiting_confirmation": False,
            "visual_config": None,
        }

    if goal.type == GoalType.CONFIRMATION:
        pending = session.pending_confirmation
        session.pending_confirmation = None  # clear flag
        if pending and pending.get("type") == "uln_source":
            logger.info("CONFIRMATION_ULN_ACCEPTED", extra={
                "session_id": session_id,
                "template_id": pending["template_id"],
            })
            # Re-render eDISH with FDA default overrides
            rendered = template_store.render_template(
                pending["template_id"],
                session.study_id,
                overrides=pending.get("overrides", {}),
            )
            if rendered:
                tmpl_rows = rendered["rows"]
                tmpl_config = rendered["template"]
                tmpl_config["_template_id"] = pending["template_id"]
                tmpl_config["_study_id"] = session.study_id
                session.last_executed_results = tmpl_rows
                session.last_truncated = rendered["truncated"]
                session.last_visual_config = tmpl_config
                if tmpl_rows:
                    session.last_columns = list(tmpl_rows[0].keys())
                    session.last_row_count = len(tmpl_rows)
                explanation = (
                    "Here is the eDISH plot using FDA standard ULN values. "
                    "The footnote indicates the ULN source."
                )
                session_manager.append_turn(
                    session_id, message, explanation, [],
                    msg_type="template_render",
                )
                return {
                    "response": explanation,
                    "sql": f"__template__:{pending['template_id']}",
                    "phi_warning": None,
                    "awaiting_confirmation": False,
                    "executed_results": tmpl_rows,
                    "truncated": rendered["truncated"],
                    "visual_config": tmpl_config,
                }
        # Fallback if pending was malformed
        return _run_agentic_loop(session_id, message, persona)

    if goal.type == GoalType.VISUAL_REFINEMENT:
        if session.last_visual_config:
            return _run_visual_refinement(session_id, message, persona)
        # No visual config yet — LLM misclassified; route to agentic loop

    # Query refinement — inject previous SQL structure as context
    if goal.type == GoalType.REFINEMENT and session.last_sql:
        context = _format_refinement_context(session.last_sql, message)
        return _run_agentic_loop(session_id, message, persona, extra_context=context)

    # Everything else → agentic loop (LLM decides the approach)
    return _run_agentic_loop(session_id, message, persona)


def _run_turn_b(
    session_id: str,
    persona: Persona,
) -> dict:
    """Turn B: user confirmed → execute SQL, analyze results.

    On 0 rows, launches agentic loop to investigate silently
    (LLM checks actual column values, fixes SQL, auto-executes).
    """
    session = session_manager.get_session(session_id)
    if session is None:
        raise ValueError(f"Session not found: {session_id}")

    # Use the question that was stored when SQL was proposed — not heuristic history walk
    last_question = session.last_sql_question or skill_runner._get_last_user_question(session)
    result = skill_runner.execute_pending_sql(session_id, persona)

    rows = result.get("executed_results")
    if rows is not None and len(rows) == 0:
        # 0 rows — let the LLM investigate using tools
        failed_sql = result.get("sql", "")
        if failed_sql and last_question:
            logger.info("ZERO_ROW_AGENTIC_INVESTIGATION", extra={
                "session_id": session_id,
                "failed_sql": failed_sql[:200],
            })
            context = (
                f"The query I just ran returned 0 rows:\n"
                f"```sql\n{failed_sql}\n```\n\n"
                f"Use execute_query to check what values actually exist "
                f"in the columns I filtered on. Then either propose a "
                f"corrected query via propose_query, or explain why no "
                f"data exists via present_answer."
            )
            recovered = _run_agentic_loop(
                session_id, last_question, persona,
                extra_context=context,
            )
            if recovered and (
                recovered.get("awaiting_confirmation")
                or recovered.get("executed_results")
                or "no" not in recovered.get("response", "").lower()[:50]
            ):
                return recovered

        # Investigation didn't recover — tell user
        if result.get("response"):
            result["response"] += "\n\nThe query returned no results."
        else:
            result["response"] = "The query returned no results."

    return result


# ── Main entry point ──

def run(
    session_id: str,
    message: str,
    persona: Persona = Persona.NON_TECHNICAL,
) -> dict:
    """Agent loop entry point. Replaces skill_runner.run_chat_turn at the router level.

    Determines if this is Turn A (new question) or Turn B (confirmation),
    then dispatches to the appropriate agent flow.

    Return dict shape is identical to skill_runner.run_chat_turn /
    execute_pending_sql, so ChatMessageResponse construction needs no changes.

    Args:
        session_id: Active session ID.
        message: User's message.
        persona: Response persona.

    Returns:
        Dict with: response, sql, phi_warning, executed_results, truncated,
        awaiting_confirmation, followup_response, followup_sql,
        followup_awaiting_confirmation.

    Raises:
        ValueError: If session not found or file_id not resolved.
    """
    session = session_manager.get_session(session_id)
    if session is None:
        raise ValueError(f"Session not found: {session_id}")

    # Turn B: user is confirming pending SQL
    if session.last_sql and skill_runner._is_confirmation(message):
        logger.info("AGENT_TURN_B", extra={
            "session_id": session_id,
            "user_msg": message,
        })
        return _run_turn_b(session_id, persona)

    # Turn A: new question or follow-up
    return _run_turn_a(session_id, message, persona)
