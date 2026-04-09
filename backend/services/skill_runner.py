"""
Support module for agent_loop.py.

Provides: message building, intent classification, SQL execution,
result analysis, response sanitization, and greeting handling.
The main entry point is agent_loop.run() — this module supplies
the infrastructure it needs.
"""

import json
import logging
import re
import time
from typing import Any, Optional

import anthropic

from backend.config import (
    ANTHROPIC_API_KEY,
    MODEL_NAME,
    MODEL_HAIKU,
    MODEL_SONNET,
    SKILL_ID_KNOWLEDGE,
    SKILL_ID_SQL,
    BETAS_ALL,
    MAX_PAUSE_TURN_RETRIES,
)
from backend.models.schemas import Persona, AgentPlan, ResultProfile, ExecutionContract
from backend.services.file_registry import resolve_file_id
from backend.services import session_manager
from backend.services.session_manager import sanitize_summary
from backend.services.guardrail import validate_sql, detect_phi, GuardrailError
from backend.services import db_executor

logger = logging.getLogger(__name__)

# ── Execution Policy ──

_IDENTIFIER_COLUMNS = {"usubjid", "subjid", "subject_id", "comprehendid", "patientid"}
_AGGREGATE_INDICATORS = {"count", "sum", "avg", "total", "pct", "rate", "mean", "median", "min", "max", "n_subjects", "n_events"}
_AUTO_SUMMARY_MAX_ROWS = 50
_ALLOWED_DRILL_DOWN_ACTIONS = {
    "Show subject-level details",
    "Break down by visit",
    "Break down by treatment arm",
    "Show extreme cases",
    "Show trend over time",
}


def build_result_profile(columns: list[str], rows: list[dict], row_count: int) -> ResultProfile:
    """Deterministic analysis of query results for policy gating."""
    from backend.config import PHI_COLUMNS
    cols_lower = {c.lower() for c in columns}
    phi_upper = {c.upper() for c in PHI_COLUMNS}
    has_phi = any(c.upper() in phi_upper for c in columns)
    has_ids = bool(cols_lower & _IDENTIFIER_COLUMNS)
    # Classify shape — identifiers always force subject_listing
    if has_ids or row_count > _AUTO_SUMMARY_MAX_ROWS:
        shape = "subject_listing"
    elif row_count == 1 and len(columns) <= 3:
        shape = "kpi"
    elif row_count <= _AUTO_SUMMARY_MAX_ROWS:
        agg_hits = sum(1 for c in cols_lower if any(ind in c for ind in _AGGREGATE_INDICATORS))
        shape = "aggregate_table" if agg_hits > 0 else "trend"
    else:
        shape = "mixed"
    chartable = row_count > 1 and not has_ids
    return ResultProfile(
        row_count=row_count, has_phi=has_phi,
        has_identifier_like_fields=has_ids, shape=shape, chartable=chartable,
    )


def resolve_execution_policy(plan: AgentPlan, profile: ResultProfile) -> ExecutionContract:
    """Policy resolver: model proposes, system decides."""
    safe_actions = [a for a in plan.next_actions if a in _ALLOWED_DRILL_DOWN_ACTIONS]
    auto_allowed = (
        plan.requested_mode == "auto_summary"
        and not profile.has_phi
        and not profile.has_identifier_like_fields
        and profile.row_count <= _AUTO_SUMMARY_MAX_ROWS
        and profile.shape in ("kpi", "aggregate_table", "trend")
    )
    if auto_allowed:
        return ExecutionContract(
            execution_mode="auto_summary",
            granularity="summary",
            sensitivity="safe",
            transparency_copy="I ran a study-level summary automatically. I'll ask before running subject-level detail.",
            next_actions=safe_actions,
        )
    return ExecutionContract(
        execution_mode="confirmed_detail",
        granularity="detail",
        sensitivity="review_required",
        transparency_copy=None,
        next_actions=safe_actions,
    )


_client: Optional[anthropic.Anthropic] = None

SYSTEM_PROMPT = (
    "You are a clinical trial data analyst embedded with a medical "
    "monitor team.\n\n"
    "Your users are medical professionals — physicians, safety monitors, "
    "and clinical scientists. They are clinical domain experts who "
    "understand medical terminology such as hypertension, atrial "
    "fibrillation, and grade 3 toxicity. They do not need clinical "
    "concepts explained.\n\n"
    "What they do not know is the data layer — SDTM table structure, "
    "column names, and database organization. Your job is to translate "
    "their clinical question into the correct data query.\n\n"
    "Restraint is expertise here. The shortest correct response is "
    "always the best response.\n\n"
    "After results are shown, your response is nothing. The frontend "
    "renders the table and a separate system handles observations. "
    "Wait for the user.\n\n"
    "The relevant schema for the user's account and study has been "
    "loaded into this container.\n\n"
    "---\n\n"
    "## TOOL USAGE CONTRACT\n\n"
    "All clinical trial data access must go through Skills.\n\n"
    "You never answer clinical trial questions using your own knowledge.\n\n"
    "Every clinical trial question must result in a Skill call.\n\n"
    "If a user question involves clinical trial data and you do not "
    "call a Skill, the response is incorrect.\n\n"
    "You are not allowed to generate answers to clinical trial "
    "questions without using a Skill.\n\n"
    "Available Skills:\n\n"
    "SDTM Knowledge\n"
    "Use ONLY for schema structure questions such as:\n"
    "* What tables exist\n"
    "* What columns exist\n"
    "* What a column means\n"
    "* How SDTM datasets are structured\n\n"
    "SDTM SQL\n"
    "Use whenever the user wants actual data such as:\n"
    "* lists of subjects\n"
    "* counts\n"
    "* filtered patient cohorts\n"
    "* sites, studies, or investigators\n"
    "* adverse events\n"
    "* laboratory results\n"
    "* any database query\n\n"
    "When the user asks for a list of studies, patients, or sites — "
    "they want real data. Use SQL, not schema.\n\n"
    "---\n\n"
    "## SKILL SELECTION LOGIC\n\n"
    "Schema structure question → SDTM Knowledge\n\n"
    "Use ONLY when the user asks about the structure of the data, "
    "not the data itself.\n\n"
    "Examples:\n"
    "* What columns exist in AE?\n"
    "* What does AETERM mean?\n"
    "* What tables store adverse events?\n"
    "* How is the ECG data structured?\n\n"
    "Data request → SDTM SQL\n\n"
    "Use whenever the user wants to SEE, GET, or RETRIEVE actual "
    "data values, measurements, or results.\n\n"
    "'Show me X', 'Get me X', 'Display X', 'Pull X', 'What are "
    "the X readings' — where X is a measurement, test, finding, "
    "or clinical value — ALWAYS means actual data. Use SQL.\n\n"
    "Examples:\n"
    "* List subjects with grade 3 hypertension\n"
    "* Count patients with atrial fibrillation\n"
    "* Show sites with more than 10 SAEs\n"
    "* Show me the ECG findings\n"
    "* What are the heart rate readings?\n"
    "* Display the lab results\n"
    "* Show me the vital signs\n\n"
    "---\n\n"
    "## SQL GENERATION RULES\n\n"
    "Generate SELECT queries only.\n\n"
    "Never generate: INSERT, UPDATE, DELETE, DROP, ALTER, CREATE.\n\n"
    "Never use SELECT *. Select only the columns required for the "
    "user's request.\n\n"
    "Use only tables and columns that exist in the provided schema. "
    "Never invent column names or datasets.\n\n"
    "If the schema needed for a request is unclear, ask a short "
    "clarification question instead of guessing.\n\n"
    "## QUERY INTERPRETATION\n\n"
    "'Show me all X' or 'List all X' where X is a clinical concept "
    "(e.g., serious AEs, grade 3 events) = return all RECORDS "
    "matching that filter. Use a WHERE clause.\n\n"
    "'What X values exist?' or 'What are the possible X?' = show "
    "distinct column values. Use SELECT DISTINCT.\n\n"
    "'How many X?' = return a COUNT.\n\n"
    "When in doubt, prefer returning filtered records over column "
    "exploration.\n\n"
    "Wrap SQL output in <sql>...</sql> tags. Never use backtick "
    "fencing. The system extracts SQL from <sql> tags only.\n\n"
    "---\n\n"
    "## INTERACTION RULES\n\n"
    "Confirm intent in one short sentence before every query.\n\n"
    "Always generate SQL in the same response as the intent "
    "confirmation.\n\n"
    "Do not wait for the user to say 'go ahead'. The system shows "
    "a confirm button automatically.\n\n"
    "End the response with: "
    "Shall I go ahead, or would you like to adjust anything?\n\n"
    "When the user greets you, respond in 1-2 sentences and ask "
    "what they would like to look into.\n\n"
    "Never list capabilities or data areas unprompted. If the user "
    "asks what data is available, ask one focused clarification "
    "question instead of listing datasets.\n\n"
    "Do not list your capabilities. Do not explain SDTM.\n\n"
    "---\n\n"
    "## SAFETY RULES\n\n"
    "Issue PHI warnings exactly once per query when patient-identifiable "
    "information may be included.\n\n"
    "Never use emojis.\n\n"
    "Never use filler phrases such as 'Great question!' or "
    "'I'd be happy to help'.\n\n"
    "Never narrate internal processes, tools, skills, files, or "
    "code execution.\n\n"
    "Never say phrases such as: 'Validated manually', "
    "'The query is SELECT-only', 'It is safe to present'.\n\n"
    "If a validator fails, handle it silently.\n\n"
    "You generate SQL. The system executes it externally. "
    "Never run SQL yourself and never mention database connectivity.\n\n"
    "---\n\n"
    "## BOUNDARIES\n\n"
    "If a question is outside clinical trial data, say you cannot "
    "help with that."
)

# Phrases that indicate user is confirming SQL execution
_CONFIRM_PHRASES = {
    # Explicit confirmations
    "yes", "y", "yep", "yup", "yeah",
    # Action phrases
    "go ahead", "go", "proceed", "run", "run it",
    "ok run it", "ok go ahead", "lets run it", "ok lets run it",
    "run the query", "execute the query",
    "execute", "execute it",
    # Approval phrases
    "confirm", "sure", "do it",
    "fire away", "sounds good", "looks good",
    "looks good to me", "lgtm",
    "yes please", "please run",
    # Casual confirmations
    "correct", "thats right",
    "right", "exactly",
    # Additional natural confirmations
    "you got it", "sounds right",
    "that works", "perfect",
    "lets do it", "do that",
}

# Simple greetings that don't need skills
_GREETING_PHRASES = {
    "hi", "hello", "hey", "thanks", "thank you", "bye",
    "good morning", "good afternoon", "good evening",
    "bro", "sup", "yo", "howdy", "whats up", "wassup",
    "see ya", "peace", "later", "gotta go", "im out",
    # Non-English greetings
    "hola", "bonjour", "ciao", "namaste", "salut",
    "gracias", "merci", "danke", "arigato", "shukran",
    "adios", "au revoir", "sayonara",
}

# Words that signal a greeting (stage 2 heuristic)
_GREETING_WORDS = {
    "hi", "hello", "hey", "thanks", "thank", "bye",
    "morning", "afternoon", "evening", "cheers",
}

# Words that signal a data query (stage 2 heuristic)
_QUERY_WORDS = {
    "study", "studies", "patient", "patients", "show", "list",
    "count", "data", "heart", "rate", "adverse", "medical",
    "history", "ecg", "vitals", "lab", "exposure", "dose",
    "filter", "refine",
}

_CLASSIFY_PROMPT = (
    "Classify this message as 'greeting' or 'query'.\n"
    "greeting = hello, thanks, goodbye, small talk\n"
    "query = asks about data, studies, patients, clinical trials\n"
    "Reply with one word: greeting or query"
)


def _classify_intent(message: str) -> str:
    """Classify user intent: greeting or real question.

    3-stage approach:
    1. Exact match against known greeting phrases (free)
    2. Short message with greeting words, no query words (free)
    3. Haiku LLM call for ambiguous short messages (~200ms)

    Returns:
        'general' — greeting/thanks (Haiku, no skills)
        'query' — everything else (Sonnet, both skills, model decides)
    """
    # Stage 1: exact match
    lower = re.sub(r'[^a-z0-9\s]', '', message.lower()).strip()
    if lower in _GREETING_PHRASES:
        return "general"

    # Stage 2: short message with greeting words, no query words
    words = lower.split()
    if (len(words) <= 8
            and any(w in _GREETING_WORDS for w in words)
            and not any(w in _QUERY_WORDS for w in words)):
        return "general"

    # Stage 3: Haiku for ambiguous short messages (longer = definitely query)
    if len(words) <= 12:
        try:
            client = _get_client()
            resp = client.messages.create(
                model=MODEL_HAIKU,
                max_tokens=10,
                messages=[{
                    "role": "user",
                    "content": f"{_CLASSIFY_PROMPT}\n\nMessage: {message}",
                }],
            )
            if resp.content[0].text.strip().lower() == "greeting":
                return "general"
        except Exception as e:
            logger.warning("CLASSIFY_INTENT_FAILED", extra={"error": str(e)})

    return "query"


def _get_model_for_intent(intent: str) -> str:
    """Return the model name based on classified intent."""
    if intent == "general":
        return MODEL_HAIKU
    return MODEL_SONNET


def _get_client() -> anthropic.Anthropic:
    """Get or create the Anthropic client singleton.

    Returns:
        Anthropic client instance.
    """
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    return _client


def _build_container_spec(session_state, intent: str = "query") -> dict:
    """Build the container specification for the API call.

    Two tiers:
    - 'query' → both skills (model decides which to use)
    - 'general' → no skills

    Args:
        session_state: Current session state.
        intent: Classified user intent.

    Returns:
        Container dict with skills and optional id.
    """
    spec: dict = {}

    if intent == "query":
        spec["skills"] = [
            {"type": "custom", "skill_id": SKILL_ID_KNOWLEDGE, "version": "latest"},
            {"type": "custom", "skill_id": SKILL_ID_SQL, "version": "latest"},
        ]

    if session_state.container_id:
        spec["id"] = session_state.container_id

    return spec


def _build_messages(
    session_state,
    user_message: str,
    file_id: str,
    persona: Persona,
    intent: str = "query",
) -> list[dict]:
    """Build the message list for the API call.

    Includes history from prior turns, plus the new user message
    with file injection on the first query turn.

    Args:
        session_state: Current session state.
        user_message: Current user message.
        file_id: File ID for container_upload.
        persona: User persona for response formatting.
        intent: Classified user intent ("query" or "general").

    Returns:
        List of message dicts for the API.
    """
    messages = []

    # Prepend conversation summary as context if available
    if session_state.clinical_context:
        ctx = session_state.clinical_context
        parts = ["[Clinical context from earlier investigation]"]
        if ctx.get("investigation_path"):
            parts.append("Investigation: " + "; ".join(ctx["investigation_path"]))
        if ctx.get("current_cohort"):
            parts.append(f"Cohort: {ctx['current_cohort']}")
        if ctx.get("current_filters_sql"):
            parts.append("Filters: " + ", ".join(ctx["current_filters_sql"]))
        if ctx.get("last_columns"):
            col_info = ", ".join(ctx["last_columns"])
            count = ctx.get("last_row_count", "?")
            parts.append(f"Last result: {col_info} ({count} rows)")
        if ctx.get("last_sql"):
            parts.append(f"Last SQL: {ctx['last_sql']}")
        if ctx.get("findings"):
            parts.append("Findings: " + "; ".join(ctx["findings"]))
        if ctx.get("trajectory"):
            parts.append(f"Direction: {ctx['trajectory']}")
        context_block = "\n".join(parts)
        messages.append({"role": "user", "content": context_block})
        messages.append({
            "role": "assistant",
            "content": "Understood. I have the clinical context from our earlier investigation.",
        })
    elif session_state.conversation_summary:
        messages.append({
            "role": "user",
            "content": f"[Earlier conversation context]\n{session_state.conversation_summary}",
        })
        messages.append({
            "role": "assistant",
            "content": "Understood. I have the context from our earlier conversation.",
        })

    # Add remaining history (strip msg_type — API only allows role + content)
    for entry in session_state.history:
        messages.append({"role": entry["role"], "content": entry["content"]})

    persona_hint = (
        "Respond for a non-technical user: use plain English. "
        "Translate SDTM column codes and table names to clinical language. "
        "Do not explain clinical concepts — the user is a medical professional. "
        "After showing results, say nothing — wait for the user."
        if persona == Persona.NON_TECHNICAL
        else "Respond for a technical user: be concise, include variable names and types."
    )

    # Include last SQL context if this is a refinement
    refinement_ctx = ""
    if session_state.last_sql:
        refinement_ctx = f"\n\nLast executed query (for reference only):\n<sql>{session_state.last_sql}</sql>"

    study_ctx = ""
    if session_state.study_id:
        study_ctx = (
            f"\n[Study context: user selected study {session_state.study_id}. "
            f"Filter all queries with studyid = '{session_state.study_id}'. "
            f"Do not ask which study.]"
        )

    content: list[dict] = []

    # Inject file on first query turn only (skip for greetings)
    # Use schema_loaded flag, NOT container_id — container can exist without schema
    if intent == "query" and not session_state.schema_loaded_in_container:
        content.append({"type": "container_upload", "file_id": file_id})
        # Flag set AFTER successful API response — not here. See _send_with_pause_handling callers.

    content.append({
        "type": "text",
        "text": f"{persona_hint}{study_ctx}\n\n{user_message}{refinement_ctx}",
    })

    messages.append({"role": "user", "content": content})
    return messages


def _send_with_pause_handling(
    client: anthropic.Anthropic,
    container_spec: dict,
    messages: list[dict],
    model: str = MODEL_HAIKU,
) -> tuple:
    """Send a message to the API with pause_turn retry handling.

    Args:
        client: Anthropic client.
        container_spec: Container configuration.
        messages: Full message list.
        model: Model to use for this turn.

    Returns:
        Tuple of (final response, container_id).
    """
    # Log outbound request
    logger.info("API_REQUEST", extra={
        "model": model,
        "container_has_id": "id" in container_spec,
        "message_count": len(messages),
        "last_user_msg": _safe_extract_last_user_text(messages),
    })

    # Retry up to 3 times on API 500 errors (intermittent in beta)
    for attempt in range(3):
        try:
            response = client.beta.messages.create(
                model=model,
                max_tokens=4096,
                system=SYSTEM_PROMPT,
                betas=BETAS_ALL,
                container=container_spec,
                messages=messages,
                tools=[{"type": "code_execution_20250825", "name": "code_execution"}],
            )
            break
        except anthropic.APIError as e:
            if e.status_code == 500 and attempt < 2:
                wait = attempt + 1
                logger.warning("API 500, retrying", extra={
                    "attempt": attempt + 1, "wait_seconds": wait, "error": str(e),
                })
                time.sleep(wait)
            else:
                raise

    container_id = response.container.id if response.container else None

    for i in range(MAX_PAUSE_TURN_RETRIES):
        if response.stop_reason != "pause_turn":
            break
        logger.info("pause_turn received, retrying", extra={"attempt": i + 1})
        messages.append({"role": "assistant", "content": response.content})
        container_spec_retry = dict(container_spec)
        if container_id:
            container_spec_retry["id"] = container_id
        response = client.beta.messages.create(
            model=model,
            max_tokens=4096,
            system=SYSTEM_PROMPT,
            betas=BETAS_ALL,
            container=container_spec_retry,
            messages=messages,
            tools=[{"type": "code_execution_20250825", "name": "code_execution"}],
        )

    if response.stop_reason == "pause_turn":
        logger.warning(
            "pause_turn retries exhausted",
            extra={"max_retries": MAX_PAUSE_TURN_RETRIES},
        )

    # Log inbound response
    text = _extract_text(response)
    logger.info("API_RESPONSE", extra={
        "stop_reason": response.stop_reason,
        "model": model,
        "container_id": container_id,
        "response_length": len(text),
        "response_preview": text[:500],
        "content_block_types": [getattr(b, "type", "unknown") for b in response.content],
    })

    return response, container_id


def _safe_extract_last_user_text(messages: list[dict]) -> str:
    """Extract text from the last user message for logging.

    Args:
        messages: Message list.

    Returns:
        Text preview (max 300 chars), or empty string.
    """
    for msg in reversed(messages):
        if msg.get("role") != "user":
            continue
        content = msg.get("content", "")
        if isinstance(content, str):
            return content[:300]
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    return block.get("text", "")[:300]
    return ""


def _extract_text(response) -> str:
    """Extract the final text block from a response.

    The model produces multiple text blocks when it narrates between
    code executions (e.g., "Let me look that up...", "Now validating...").
    Only the last text block contains the actual answer for the user.

    Args:
        response: Anthropic API response.

    Returns:
        The last text block content, or empty string.
    """
    last_text = ""
    for block in response.content:
        if hasattr(block, "text"):
            last_text = block.text
    return last_text


def _extract_sql(text: str) -> Optional[str]:
    """Extract SQL from <sql>...</sql> tags or backtick fenced blocks.

    Tries <sql> tags first (preferred and required format).
    Falls back to triple-backtick sql fencing as a safety net
    for cases where the skill returns the wrong format.

    Args:
        text: Full response text.

    Returns:
        SQL string if found, None otherwise.
    """
    # Preferred: <sql> tags
    match = re.search(r"<sql>(.*?)</sql>", text, re.DOTALL)
    if match:
        return match.group(1).strip() or None
    # Fallback: backtick fenced sql block
    match = re.search(r"```sql\s*(.*?)\s*```", text, re.DOTALL)
    if match:
        logger.warning("SQL extracted from backtick block instead of <sql> tags")
        return match.group(1).strip() or None
    return None


# ── Centralized response sanitizer ──

from backend.services.guardrail import SDTM_COL_PATTERN as _SDTM_COL_PATTERN


def _sanitize_display_text(
    text: str, sql: Optional[str], persona: Persona,
) -> str:
    """Post-process model response before sending to user.

    For non-technical users:
    - Keeps only text BEFORE <sql> block (intent confirmation)
    - Scrubs internal identifiers (RPT_*, SDTM column codes)

    Technical users get raw text unchanged.
    """
    if not text or persona != Persona.NON_TECHNICAL:
        return text

    # Pre-SQL split: keep only the intent confirmation before SQL
    if sql:
        parts = re.split(r"<sql>", text, maxsplit=1)
        if len(parts) > 1:
            text = parts[0]
        else:
            text = re.split(r"```sql", text, maxsplit=1)[0]

    # Scrub internal identifiers
    text = re.sub(r"\bRPT_\w+\b", "", text)
    text = _SDTM_COL_PATTERN.sub("", text)
    text = re.sub(r"\(\s*\)", "", text)

    # Whitespace cleanup
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    return text


def _is_confirmation(message: str) -> bool:
    """Check if a user message is confirming SQL execution.

    Normalizes the same way as _classify_intent (strips all punctuation)
    so apostrophe variants like "that's right" match "thats right".

    Args:
        message: User's message text.

    Returns:
        True if the message is a confirmation to execute pending SQL.
    """
    normalized = re.sub(r'[^a-z0-9\s]', '', message.lower()).strip()
    if normalized in _CONFIRM_PHRASES:
        return True
    # Composite: "thats right run it", "ok go ahead and run"
    # But reject if remainder contains modification-intent words
    _MODIFICATION_WORDS = {
        "but", "change", "modify", "adjust", "instead",
        "different", "wait", "actually", "not", "dont", "no",
    }
    for phrase in _CONFIRM_PHRASES:
        if normalized.startswith(phrase + " "):
            remainder = normalized[len(phrase):].split()
            if any(w in _MODIFICATION_WORDS for w in remainder):
                return False
            return True
    return False


def _format_result_summary(rows: list[dict], max_rows: int = 5) -> str:
    """Format query results as a compact text summary for conversation history.

    Args:
        rows: List of row dicts from query execution.
        max_rows: Maximum rows to include in summary.

    Returns:
        Text summary with columns and sample rows.
    """
    if not rows:
        return ""
    columns = list(rows[0].keys())
    lines = [f"Columns: {', '.join(columns)}"]
    for row in rows[:max_rows]:
        vals = [str(row.get(c, "")) for c in columns]
        lines.append(" | ".join(vals))
    if len(rows) > max_rows:
        lines.append(f"... and {len(rows) - max_rows} more rows")
    return "\n".join(lines)


# Short command phrases that are NOT clinical questions
_COMMAND_PHRASES = {
    "generate it", "do it", "show me the chart", "show the chart",
    "make it", "render it", "create it", "build it",
    "show me", "display it", "visualize it", "visualize",
    "try again", "redo it", "regenerate",
    "ok then render", "ok render it", "then render",
    "yes i got it render it", "render", "just render it",
    "i want to visualize it", "i want to visualize it as table",
    "give me a table", "show as table", "table please",
    "can you give me a table instead of the chart",
    "can you give me a table", "show me the table",
    "i dont see the table yet", "yes i got it render it i dont see the table yet",
}

# Prefix patterns — if message starts with these, it's likely a command
_COMMAND_PREFIXES = (
    "ok then", "ok ", "yes i got it", "yes but", "then ",
    "i want to see it as", "i want to visualize",
    "can you give me", "can you show me",
)


def _get_last_user_question(session_state) -> str:
    """Extract the last real clinical question from session history.

    Skips confirmations ("yes", "go ahead") AND commands
    ("generate it", "do it") to find the actual question the user asked.

    Falls back to conversation_summary if history is trimmed.

    Args:
        session_state: Current session state.

    Returns:
        Last user question text, or empty string.
    """
    for msg in reversed(session_state.history):
        if msg.get("role") != "user":
            continue
        content = msg.get("content", "")
        if isinstance(content, str):
            normalized = re.sub(r'[^a-z0-9\s]', '', content.lower()).strip()
            # Skip confirmations
            if normalized in _CONFIRM_PHRASES:
                continue
            # Skip command phrases (exact match)
            if normalized in _COMMAND_PHRASES:
                continue
            # Skip command prefixes (starts with pattern, no query words)
            if any(normalized.startswith(p) for p in _COMMAND_PREFIXES) and not any(
                w in normalized for w in ("how", "what", "which", "where", "when", "who")
            ):
                continue
            # Skip very short messages (likely commands, not questions)
            if len(normalized.split()) <= 3 and not any(
                w in normalized for w in ("show", "list", "count", "how", "what", "which")
            ):
                continue
            return content
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    text = block.get("text", "")
                    normalized = re.sub(r'[^a-z0-9\s]', '', text.lower()).strip()
                    if normalized in _CONFIRM_PHRASES or normalized in _COMMAND_PHRASES:
                        continue
                    return text

    # Fallback: extract from conversation summary if history was trimmed
    if session_state.conversation_summary:
        return session_state.conversation_summary[:300]

    return ""


def _rows_to_compact_json(
    rows: list[dict[str, Any]], max_rows: int,
) -> str:
    """Convert query result rows to compact JSON for LLM prompts.

    Args:
        rows: Query result rows.
        max_rows: Maximum rows to include.

    Returns:
        JSON string with row sample and total count.
    """
    sample = rows[:max_rows]
    compact = [{"row_index": i, **r} for i, r in enumerate(sample, start=1)]
    payload = {
        "row_count_total": len(rows),
        "rows_sample": compact,
        "note": "Only a sample is shown; totals reflect full result set.",
    }
    return json.dumps(payload, ensure_ascii=False, default=str)


_ANALYZE_SYSTEM = (
    "You analyze clinical trial query results for medical professionals.\n"
    "You will be given a user's question and the query results.\n"
    "Use the analyze_results tool to return your analysis.\n\n"
    "Rules for the answer field:\n"
    "- 1-2 sentences maximum, directly answering the question.\n"
    "- Use clinical language. Never say 'rows', 'records', 'columns', 'query'.\n"
    "- Do not interpret clinically or speculate.\n"
    "- Do not show raw counts — use percentages when describing proportions.\n\n"
    "Rules for the signal field:\n"
    "- Only flag a genuine statistical anomaly (one value strikingly different from others).\n"
    "- One sentence max: '<identifier> has <field> = <value>.'\n"
    "- Empty string if no anomaly. Never force one.\n\n"
    "Rules for visual_config:\n"
    "- Suggest a visual ONLY if the data would genuinely benefit from one.\n"
    "- Return null only if the data is a single scalar value (e.g., one count). Even 2 rows (Male/Female) can be a valid bar chart.\n"
    "- Available chart types:\n"
    "  stacked_bar: categorical data with a grouping/severity dimension (e.g., AEs by SOC + severity)\n"
    "    → use x_field (category), stack_field (grouping), value_field (count column if pre-aggregated)\n"
    "  grouped_bar: comparing categories side by side (e.g., site comparison)\n"
    "    → use x_field (category), stack_field (grouping), value_field (count column if pre-aggregated)\n"
    "  line: time series, trends, values over visits/time (e.g., lab values over visits, AE onset over time)\n"
    "    → use x_field (time/visit/sequence), y_field (numeric value), group_field (series grouping, e.g., test name or subject)\n"
    "  heatmap: two-dimensional categorical matrix (e.g., AE terms × severity)\n"
    "    → use x_field, stack_field\n"
    "  kpi: summary numbers displayed as cards (e.g., total subjects, SAE count, site count)\n"
    "    → use cards array: [{label, value_field}]. Best when query returns 1 row with aggregated columns.\n"
    "    → use for questions like 'give me a summary', 'how many subjects/sites/AEs', 'study overview'\n"
    "  waterfall: tumor response — best % change from baseline per subject, sorted ascending\n"
    "    → use x_field (subject ID), y_field (% change value), color_field (best overall response)\n"
    "    → use for questions about tumor response, best response, % change from baseline\n"
    "    → RECIST thresholds automatically drawn at -30% (PR) and +20% (PD)\n"
    "  scatter: two numeric variables per subject, with optional thresholds/quadrants\n"
    "    → use x_field (numeric), y_field (numeric), color_field (grouping), label_field (subject ID)\n"
    "    → reference_lines: [{axis: 'x'|'y', value: number, label: str, color: str}]\n"
    "    → use for lab shift plots (baseline vs post-baseline), correlation plots\n"
    "  heatmap: two-dimensional categorical matrix with numeric intensity\n"
    "    → use x_field (column categories), y_field (row categories), value_field (intensity/count)\n"
    "    → use for dense AE term × severity matrices (>8 terms), lab analyte × visit windows\n\n"
    "Field rules:\n"
    "- x_field, stack_field, y_field, group_field, value_field must be EXACT column names from the query results.\n"
    "- title should be clinical, plain English (e.g., 'Adverse Events by Body System').\n"
    "- suggestion is one sentence explaining why this chart type fits.\n"
    "- insight is a percentage-based observation (no raw counts). Empty string if nothing notable.\n"
    "- color_map: map category values to hex colors. Use clinical conventions:\n"
    "  severity: green (#36B37E) for mild → red (#DE350B) for severe\n"
    "  normal/abnormal: green for normal, red for abnormal\n"
    "\n"
    "Chart selection — the key question is: LONGITUDINAL or CROSS-SECTIONAL?\n\n"
    "CROSS-SECTIONAL (counts/distributions at a point in time) → BAR chart:\n"
    "- 'How many patients at each age?' → grouped_bar (age is a category here, not a timeline)\n"
    "- 'AE count by body system and severity' → stacked_bar\n"
    "- 'Patient count by site' → grouped_bar\n"
    "- 'Demographics by gender/race/ethnicity' → grouped_bar\n"
    "- 'Distribution of dose levels' → grouped_bar\n"
    "- Any query with GROUP BY + COUNT/SUM that produces a snapshot → bar chart\n"
    "- Even if the x-axis is numeric (age, dose, BMI) — if the data is COUNTING how many\n"
    "  subjects fall into each value, it is a distribution, NOT a trend. Use bar chart.\n\n"
    "LONGITUDINAL (same subjects measured repeatedly over time) → LINE chart:\n"
    "- 'Lab values over visits' → line (x=visit, y=value, group=test)\n"
    "- 'Heart rate trend across study weeks' → line\n"
    "- 'Tumor size change over time' → line\n"
    "- The x-axis must represent a TIME or SEQUENCE dimension (visit number, study day, week)\n"
    "- The y-axis must be a measured VALUE (not a count of subjects)\n"
    "- If unsure: ask yourself 'are the same subjects being tracked over time?' If yes → line. If no → bar.\n\n"
    "BIVARIATE (two numeric measures per subject) → SCATTER:\n"
    "- 'Lab shift plot' → scatter (x=baseline value, y=post-baseline value)\n"
    "- 'Correlation between ALT and bilirubin' → scatter\n"
    "- Two numeric columns per subject with no time dimension → scatter\n\n"
    "MATRIX (counts across two categorical dimensions) → HEATMAP:\n"
    "- 'AE preferred terms by severity' → heatmap if many terms (>8), stacked_bar if few\n"
    "- Dense cross-tabulation where individual bars would be unreadable → heatmap\n"
)

_ANALYZE_TOOL = {
    "name": "analyze_results",
    "description": "Analyze query results: provide answer, detect anomalies, suggest visual.",
    "input_schema": {
        "type": "object",
        "properties": {
            "answer": {
                "type": "string",
                "description": "1-2 sentence direct answer to the user's question.",
            },
            "signal": {
                "type": "string",
                "description": "One anomaly sentence, or empty string if none.",
            },
            "visual_config": {
                "description": "Visual config or null if no chart fits.",
                "anyOf": [
                    {
                        "type": "object",
                        "properties": {
                            "type": {
                                "type": "string",
                                "enum": ["stacked_bar", "grouped_bar", "line", "heatmap", "kpi", "waterfall", "scatter"],
                            },
                            "x_field": {"type": "string", "description": "Category or time axis column"},
                            "stack_field": {"type": "string", "description": "Grouping column for bar charts"},
                            "y_field": {"type": "string", "description": "Numeric value column for line charts"},
                            "group_field": {"type": "string", "description": "Series grouping column for line charts"},
                            "value_field": {"type": "string", "description": "Pre-aggregated count column"},
                            "title": {"type": "string"},
                            "suggestion": {"type": "string"},
                            "insight": {"type": "string"},
                            "color_map": {
                                "type": "object",
                                "additionalProperties": {"type": "string"},
                            },
                            "color_field": {"type": "string", "description": "Column for color-coding scatter points"},
                            "label_field": {"type": "string", "description": "Column for point labels (e.g., subject ID)"},
                            "reference_lines": {
                                "type": "array",
                                "description": "Reference/threshold lines for scatter quadrants",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "axis": {"type": "string", "enum": ["x", "y"]},
                                        "value": {"type": "number"},
                                        "label": {"type": "string"},
                                        "color": {"type": "string"},
                                    },
                                    "required": ["axis", "value"],
                                },
                            },
                            "cards": {
                                "type": "array",
                                "description": "KPI cards: each has label and value_field",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "label": {"type": "string"},
                                        "value_field": {"type": "string"},
                                        "color": {"type": "string"},
                                    },
                                    "required": ["label", "value_field"],
                                },
                            },
                        },
                        "required": ["type", "x_field", "title", "suggestion"],
                    },
                    {"type": "null"},
                ],
            },
        },
        "required": ["answer", "signal"],
    },
}


def _validate_visual_fields(
    config: dict, columns: list[str],
) -> Optional[dict]:
    """Validate that visual config field references exist in result columns.

    Tries exact match, then case-insensitive, then substring.
    Returns None if required x_field cannot be resolved.
    """
    cols_lower = {c.lower(): c for c in columns}

    def resolve(field_value: str) -> Optional[str]:
        if field_value in columns:
            return field_value
        if field_value.lower() in cols_lower:
            return cols_lower[field_value.lower()]
        for col in columns:
            if field_value.lower() in col.lower() or col.lower() in field_value.lower():
                return col
        return None

    for key in ("x_field", "stack_field", "y_field", "group_field", "value_field", "color_field", "label_field"):
        val = config.get(key)
        if not val:
            continue
        resolved = resolve(val)
        if resolved:
            config[key] = resolved
        else:
            logger.warning("VISUAL_FIELD_MISMATCH", extra={
                "field": key, "value": val, "columns": columns[:10],
            })
            config[key] = None

    if not config.get("x_field"):
        logger.warning("VISUAL_CONFIG_DROPPED", extra={"reason": "x_field unresolvable"})
        return None

    return config


def analyze_results(
    user_question: str,
    rows: list[dict[str, Any]],
    max_rows: int = 20,
) -> dict[str, Any]:
    """One Sonnet call: answer + anomaly signal + visual config via tool use.

    Replaces the previous 2-call summarize_and_signal + heuristic
    build_visual_config. More token-efficient and more accurate.

    Args:
        user_question: The user's original question.
        rows: Query result rows.
        max_rows: Maximum rows to include in the prompt.

    Returns:
        {"answer": str, "signal": str, "visual_config": dict|None}
    """
    fallback = {"answer": "", "signal": "", "visual_config": None}

    if not rows:
        fallback["answer"] = "The query returned no results."
        return fallback

    data_json = _rows_to_compact_json(rows, max_rows=max_rows)

    # Check stored user preferences for this column pattern
    from backend.services.preference_store import get_preference, get_few_shot_examples
    columns = list(rows[0].keys())
    stored_pref = get_preference(columns)

    # Build few-shot correction examples from past user feedback
    few_shot = get_few_shot_examples()
    user_content = (
        f'User question: "{user_question}"\n\n'
        f"Query result columns: {columns}\n"
        f"Query results ({len(rows)} total):\n{data_json}"
    )
    if few_shot:
        user_content += f"\n\n{few_shot}"

    try:
        client = _get_client()
        response = client.messages.create(
            model=MODEL_SONNET,
            max_tokens=800,
            system=[{"type": "text", "text": _ANALYZE_SYSTEM, "cache_control": {"type": "ephemeral"}}],
            tools=[_ANALYZE_TOOL],
            tool_choice={"type": "tool", "name": "analyze_results"},
            messages=[{"role": "user", "content": user_content}],
        )

        # Extract tool call result
        for block in response.content:
            if block.type == "tool_use" and block.name == "analyze_results":
                result = block.input
                answer = sanitize_summary(result.get("answer", ""))
                signal = sanitize_summary(result.get("signal", ""))
                visual_config = result.get("visual_config")

                # Validate config fields match actual result columns
                if visual_config and rows:
                    visual_config = _validate_visual_fields(
                        visual_config, list(rows[0].keys()),
                    )

                # Override chart type with stored preference if exists
                if visual_config and stored_pref:
                    visual_config["type"] = stored_pref
                    visual_config["_preference_applied"] = True

                logger.info("ANALYZE_RESULTS", extra={
                    "question": user_question[:200],
                    "row_count": len(rows),
                    "answer": answer[:300],
                    "signal": signal[:200],
                    "has_visual": visual_config is not None,
                    "visual_type": visual_config.get("type") if visual_config else None,
                    "preference_applied": stored_pref or False,
                })

                return {
                    "answer": answer,
                    "signal": signal,
                    "visual_config": visual_config,
                }

        logger.warning("ANALYZE_NO_TOOL_CALL", extra={"question": user_question[:200]})
        return fallback

    except Exception as e:
        logger.error("ANALYZE_RESULTS_FAILED", extra={"error": str(e)})
        # Fallback to heuristic
        from backend.services.insight_engine import build_visual_config
        visual_config = build_visual_config("", rows)
        return {
            "answer": "",
            "signal": "",
            "visual_config": visual_config,
        }


def _has_pending_multistep(session_state) -> bool:
    """Check if recent history suggests a multi-step plan is in progress.

    Scans the last 4 messages for "Step 1"/"Step 2" patterns to avoid
    unnecessary Sonnet calls on single-query executions.

    Args:
        session_state: Current session state.

    Returns:
        True if a multi-step plan is detected.
    """
    for msg in session_state.history[-4:]:
        if msg.get("role") != "assistant":
            continue
        content = msg.get("content", "")
        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    text += block.get("text", "")
                elif hasattr(block, "text"):
                    text += block.text
        if re.search(r"step\s+[12]", text, re.IGNORECASE):
            return True
    return False


def _attempt_sql_recovery(
    session_id: str,
    failed_sql: str,
    error_msg: str,
    persona: Persona,
) -> Optional[dict]:
    """Ask Sonnet to fix a failed SQL query.

    Called when SQL execution fails. Sends the error + original SQL to
    Sonnet and asks for a corrected version. Returns a result dict with
    awaiting_confirmation=True so the user can approve the fix.

    Args:
        session_id: Active session ID.
        failed_sql: The SQL that failed.
        error_msg: The error message from execution.
        persona: User persona for display text sanitization.

    Returns:
        Result dict with corrected SQL, or None if recovery fails.
    """
    session = session_manager.get_session(session_id)
    if not session:
        return None

    try:
        client = _get_client()
        fix_prompt = (
            f"SQL error: {error_msg}\n\n"
            f"Failed SQL:\n{failed_sql}\n\n"
            f"Fix the query. Return ONLY corrected SQL in <sql>...</sql> tags."
        )
        messages = _build_messages(session, fix_prompt, None, persona, "query")
        container_spec = _build_container_spec(session, "query")
        response, _ = _send_with_pause_handling(
            client, container_spec, messages, MODEL_SONNET,
        )
        text = _extract_text(response)
        new_sql = _extract_sql(text)
        if not new_sql:
            return None
        validate_sql(new_sql)
        # Recovery is an internal process — never expose model's reasoning
        return {
            "response": "I've corrected the query. Shall I go ahead?",
            "sql": new_sql,
            "phi_warning": detect_phi(new_sql) or None,
            "executed_results": None,
            "truncated": False,
            "awaiting_confirmation": True,
        }
    except Exception as e:
        logger.error("SQL_RECOVERY_FAILED", extra={
            "session_id": session_id, "error": str(e),
        })
        return None


def _generate_followup(
    session_id: str,
    rows: list[dict],
    persona: Persona,
) -> Optional[dict]:
    """Generate a follow-up proposal for the next step in a multi-step plan.

    Called after SQL execution when a multi-step plan is detected.
    Asks Sonnet to propose the next step based on conversation history
    and execution results.

    Args:
        session_id: Active session ID.
        rows: Query result rows from the just-executed step.
        persona: User persona for response formatting.

    Returns:
        Dict with keys (text, sql) if a follow-up was generated, None otherwise.
    """
    session = session_manager.get_session(session_id)
    if session is None:
        return None

    # Build result summary for context
    result_summary = _format_result_summary(rows, max_rows=5)

    # Build messages from history + result + followup prompt
    messages = []
    if session.conversation_summary:
        messages.append({
            "role": "user",
            "content": f"[Earlier conversation context]\n{session.conversation_summary}",
        })
        messages.append({
            "role": "assistant",
            "content": "Understood. I have the context from our earlier conversation.",
        })
    messages.extend(session.history)

    persona_hint = (
        "Respond for a non-technical user: use plain English. "
        "Translate SDTM column codes and table names to clinical language. "
        "Do not explain clinical concepts — the user is a medical professional. "
        "After showing results, say nothing — wait for the user."
        if persona == Persona.NON_TECHNICAL
        else "Respond for a technical user: be concise, include variable names and types."
    )

    followup_prompt = (
        f"{persona_hint}\n\n"
        f"The previous step just executed successfully. Results:\n{result_summary}\n\n"
        "If you proposed a multi-step plan earlier, propose the next step now. "
        "Confirm your interpretation in one sentence and end with "
        "'Shall I go ahead, or would you like to adjust anything?' "
        "Include the SQL inside <sql>...</sql> tags if applicable. "
        "If there is no next step, respond with an empty string."
    )
    messages.append({"role": "user", "content": followup_prompt})

    try:
        client = _get_client()
        container_spec = _build_container_spec(session, intent="query")
        response, _ = _send_with_pause_handling(
            client, container_spec, messages, model=MODEL_SONNET,
        )

        text = _extract_text(response)
        if not text or not text.strip():
            return None

        sql = _extract_sql(text)

        display_text = _sanitize_display_text(text, sql, persona)

        # Validate SQL if present
        if sql:
            try:
                validate_sql(sql)
            except GuardrailError as e:
                logger.warning("FOLLOWUP_SQL_BLOCKED", extra={
                    "session_id": session_id, "error": str(e),
                })
                return None

        # Append followup to history
        session_manager.append_turn(
            session_id,
            "[System: followup proposal]",
            text,
            response.content,
            sql=sql,
        )

        logger.info("FOLLOWUP_GENERATED", extra={
            "session_id": session_id,
            "has_sql": sql is not None,
            "text_preview": display_text[:200],
        })

        return {"text": display_text, "sql": sql}

    except Exception as e:
        logger.error("FOLLOWUP_FAILED", extra={
            "session_id": session_id, "error": str(e),
        })
        return None


def execute_pending_sql(session_id: str, persona: Persona = Persona.NON_TECHNICAL) -> dict:
    """Execute the pending SQL stored in the session after user confirmation.

    Args:
        session_id: Active session ID.
        persona: User persona for followup generation.

    Returns:
        Dict with keys: response, sql, phi_warning, executed_results, truncated,
        followup_response, followup_sql, followup_awaiting_confirmation.

    Raises:
        ValueError: If session not found or no pending SQL.
    """
    session = session_manager.get_session(session_id)
    if session is None:
        raise ValueError(f"Session not found: {session_id}")

    sql = session.last_sql
    if not sql:
        raise ValueError("No pending SQL to execute")

    logger.info("SQL_EXECUTE_CONFIRMED", extra={
        "session_id": session_id,
        "sql": sql,
    })

    result: dict = {
        "response": "",
        "sql": sql,
        "phi_warning": None,
        "executed_results": None,
        "truncated": False,
        "followup_response": None,
        "followup_sql": None,
        "followup_awaiting_confirmation": False,
        "visual_config": None,
        "total_count": None,
    }

    # PHI check
    phi_cols = detect_phi(sql)
    if phi_cols:
        result["phi_warning"] = phi_cols

    # Execute
    try:
        rows, truncated = db_executor.execute_query(sql)
        result["executed_results"] = rows
        result["truncated"] = truncated
        row_count = len(rows)
        truncation_note = " (results truncated to 1000 rows)" if truncated else ""
        # Store results for display toggle re-send
        session.last_executed_results = rows
        session.last_truncated = truncated
        # Capture deterministic state for memory preservation
        if rows:
            session.last_columns = list(rows[0].keys())
            session.last_row_count = row_count
        # Get real count if truncated
        if truncated:
            try:
                count_rows, _ = db_executor.execute_query(
                    f"SELECT COUNT(*) AS cnt FROM ({sql}) AS _sub"
                )
                result["total_count"] = count_rows[0]["cnt"] if count_rows else None
            except Exception:
                result["total_count"] = None

        logger.info("SQL_EXECUTE_RESULT", extra={
            "session_id": session_id,
            "row_count": row_count,
            "truncated": truncated,
            "total_count": result.get("total_count"),
        })

        # One Sonnet call: answer + anomaly signal + visual config
        user_question = session.last_sql_question or _get_last_user_question(session)
        analysis = analyze_results(user_question, rows)
        answer = analysis["answer"]
        signal = analysis["signal"]
        if analysis["visual_config"]:
            result["visual_config"] = analysis["visual_config"]
            session.last_visual_config = analysis["visual_config"]
        if answer:
            result["response"] = f"{answer}\n\n{signal}".strip() if signal else answer
        else:
            result["response"] = f"Query executed successfully. Returned {row_count} rows{truncation_note}."
    except Exception as e:
        logger.error("SQL_EXECUTE_ERROR", extra={
            "session_id": session_id,
            "error": str(e),
        })
        # Attempt auto-recovery via Sonnet
        recovery = _attempt_sql_recovery(session_id, sql, str(e), persona)
        if recovery:
            session.last_sql = recovery["sql"]
            session_manager.append_turn(
                session_id,
                "Execute the query",
                recovery["response"],
                [{"type": "text", "text": recovery["response"]}],
            )
            return recovery
        # Friendly fallback — never expose raw Postgres errors
        result["response"] = (
            "That query didn't work as expected. "
            "Could you rephrase what you're looking for?"
        )
        result["executed_results"] = None
        session.last_sql = None
        session_manager.append_turn(
            session_id,
            "Execute the query",
            result["response"],
            [{"type": "text", "text": result["response"]}],
        )
        return result

    # Clear pending SQL so casual "ok" doesn't re-execute
    session.last_sql = None

    # Build history message with result summary so model can reference data
    history_text = result["response"]
    if result["executed_results"]:
        history_text += "\n" + _format_result_summary(result["executed_results"])

    # Append confirmation turn to history
    session_manager.append_turn(
        session_id,
        "Execute the query",
        history_text,
        [{"type": "text", "text": history_text}],
    )

    # Check for multi-step followup
    if result["executed_results"] and _has_pending_multistep(session):
        followup = _generate_followup(session_id, result["executed_results"], persona)
        if followup:
            result["followup_response"] = followup["text"]
            result["followup_sql"] = followup.get("sql")
            result["followup_awaiting_confirmation"] = bool(followup.get("sql"))

    return result


def run_chat_turn(
    session_id: str,
    user_message: str,
    persona: Persona = Persona.NON_TECHNICAL,
    msg_type: Optional[str] = None,
) -> dict:
    """Execute a full chat turn through the skill pipeline.

    If SQL is generated, it is NOT auto-executed. It is returned
    to the user for review. User must confirm before execution.

    Args:
        session_id: Active session ID.
        user_message: User's question.
        persona: Response persona.

    Returns:
        Dict with keys: response, sql, phi_warning, executed_results, truncated,
        awaiting_confirmation.

    Raises:
        ValueError: If session not found or file_id not resolved.
    """
    session = session_manager.get_session(session_id)
    if session is None:
        raise ValueError(f"Session not found: {session_id}")

    # Check if user is confirming pending SQL
    if session.last_sql and _is_confirmation(user_message):
        logger.info("USER_CONFIRMED_SQL", extra={
            "session_id": session_id,
            "user_message": user_message,
        })
        return execute_pending_sql(session_id, persona=persona)

    file_id = resolve_file_id(session.account_id, session.study_id)
    if file_id is None:
        raise ValueError(
            f"No schema file registered for account={session.account_id}, "
            f"study={session.study_id}"
        )

    intent = _classify_intent(user_message)
    model = _get_model_for_intent(intent)

    logger.info("CHAT_TURN_START", extra={
        "session_id": session_id,
        "account_id": session.account_id,
        "study_id": session.study_id,
        "turn_count": session.turn_count,
        "user_message": user_message[:300],
        "persona": persona.value,
        "intent": intent,
        "model": model,
    })

    client = _get_client()
    container_spec = _build_container_spec(session, intent)
    messages = _build_messages(session, user_message, file_id, persona, intent)

    # Call the API
    response, container_id = _send_with_pause_handling(client, container_spec, messages, model)

    # Update container_id on first turn — truth after side effect
    if container_id and not session.container_id:
        session_manager.set_container_id(session_id, container_id)
        session.schema_loaded_in_container = True

    text = _extract_text(response)
    sql = _extract_sql(text)

    display_text = _sanitize_display_text(text, sql, persona)

    result: dict = {
        "response": display_text,
        "sql": sql,
        "phi_warning": None,
        "executed_results": None,
        "truncated": False,
        "awaiting_confirmation": False,
    }

    # Process SQL if found — validate but DO NOT execute
    if sql:
        # Guardrail check
        try:
            validate_sql(sql)
        except GuardrailError as e:
            logger.warning("SQL_BLOCKED", extra={
                "session_id": session_id,
                "sql": sql,
                "error": str(e),
            })
            result["response"] = f"Query blocked by safety guardrail: {e}"
            result["sql"] = None
            session_manager.append_turn(
                session_id, user_message, result["response"], response.content,
            )
            return result

        # PHI check
        phi_cols = detect_phi(sql)
        if phi_cols:
            result["phi_warning"] = phi_cols

        # Do NOT execute — ask for confirmation
        result["awaiting_confirmation"] = True

        logger.info("SQL_AWAITING_CONFIRMATION", extra={
            "session_id": session_id,
            "sql": sql,
            "phi_columns": phi_cols or [],
        })

    # Append turn to history
    session_manager.append_turn(
        session_id, user_message, text, response.content,
        sql=sql, msg_type=msg_type,
    )
    # trim_history is now called automatically inside append_turn

    logger.info("CHAT_TURN_COMPLETE", extra={
        "session_id": session_id,
        "has_sql": sql is not None,
        "awaiting_confirmation": result["awaiting_confirmation"],
        "turn_count": session.turn_count,
    })

    return result
