"""
In-memory session manager for chat conversations.

Tracks container_id, message history, and last SQL per session.
"""

import logging
import re
import uuid
from typing import Optional

import anthropic

from backend.config import MAX_HISTORY_TURNS, ANTHROPIC_API_KEY, MODEL_HAIKU, MODEL_SONNET, BETAS_ALL
from backend.models.schemas import SessionState

logger = logging.getLogger(__name__)

_SUMMARY_PROMPT = (
    "Summarize this clinical trial chat conversation for use as "
    "context in future turns. Maximum 150 words. "
    "Past tense. Third person. Factual only.\n\n"
    "INCLUDE:\n"
    "- Which study the user is working with\n"
    "- What clinical data they looked at, in plain English\n"
    "  (e.g. 'heart rate readings after first dose', "
    "'medical history for patient 112-114-5112-212')\n"
    "- What the results showed, in plain English\n"
    "  (e.g. '18 patients returned, one had notably elevated heart rate')\n"
    "- Any question that remains unresolved\n\n"
    "DO NOT INCLUDE:\n"
    "- SQL queries or fragments (no SELECT, FROM, WHERE, JOIN)\n"
    "- SDTM column codes (no mhterm, egdtc, exstdtc, usubjid, "
    "egtestcd, egstresn, mhstdtc, comprehendid, or similar)\n"
    "- Internal table names (no RPT_MH, RPT_EG, RPT_AE, RPT_EX, "
    "RPT_STUDY_DETAIL, or any RPT_ prefix)\n"
    "- Recommendations or next steps\n"
    "- Interpretation of results\n"
    "- Technical implementation details\n\n"
    "Use only clinical language a physician would use."
)

from backend.services.guardrail import SDTM_COL_PATTERN as _SDTM_COL_PATTERN


def sanitize_summary(text: str) -> str:
    """Scrub SQL and internal identifiers from Haiku-generated summaries.

    Applied to both conversation summaries and result summaries.
    Always runs regardless of persona — summaries should never contain
    raw SQL or internal table/column names.
    """
    if not text:
        return text

    # SQL scrubbing
    text = re.sub(r"<sql>.*?</sql>", "", text, flags=re.DOTALL)
    text = re.sub(r"```sql\s*.*?\s*```", "", text, flags=re.DOTALL)
    text = re.sub(r"```\s*```", "", text)
    text = re.sub(
        r"SELECT\s+.+?\s+FROM\s+\w+", "[query details]",
        text, flags=re.DOTALL | re.IGNORECASE,
    )

    # Internal identifier scrubbing
    text = re.sub(r"\bRPT_\w+\b", "", text)
    text = _SDTM_COL_PATTERN.sub("", text)

    # Cleanup
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"\s{2,}", " ", text).strip()

    return text


# In-memory session store
_sessions: dict[str, SessionState] = {}


def create_session(account_id: str, study_id: Optional[str] = None) -> str:
    """Create a new chat session.

    Args:
        account_id: Account identifier.
        study_id: Optional study identifier.

    Returns:
        New session_id.
    """
    session_id = str(uuid.uuid4())
    _sessions[session_id] = SessionState(
        session_id=session_id,
        account_id=account_id,
        study_id=study_id,
    )
    logger.info(
        "Session created",
        extra={"session_id": session_id, "account_id": account_id, "study_id": study_id},
    )
    return session_id


def get_session(session_id: str) -> Optional[SessionState]:
    """Retrieve a session by ID.

    Args:
        session_id: Session identifier.

    Returns:
        SessionState if found, None otherwise.
    """
    return _sessions.get(session_id)


def append_turn(
    session_id: str,
    user_msg: str,
    assistant_msg: str,
    assistant_content: list,
    sql: Optional[str] = None,
    msg_type: Optional[str] = None,
) -> None:
    """Append a conversation turn to the session history.

    Args:
        session_id: Session identifier.
        user_msg: User's message text.
        assistant_msg: Assistant's text response.
        assistant_content: Raw assistant content blocks for API replay.
        sql: Optional SQL extracted from this turn.
        msg_type: Message classification tag for memory filtering.
    """
    session = _sessions.get(session_id)
    if session is None:
        logger.error("Session not found for append", extra={"session_id": session_id})
        return

    user_entry = {"role": "user", "content": user_msg}
    if msg_type:
        user_entry["msg_type"] = msg_type
    session.history.append(user_entry)
    session.history.append({"role": "assistant", "content": assistant_content})
    session.turn_count += 1

    if sql:
        session.last_sql = sql

    logger.info(
        "Turn appended",
        extra={"session_id": session_id, "turn_count": session.turn_count},
    )

    # Auto-trim: keep history bounded. Runs after every append so neither
    # agent_loop nor legacy paths can forget to trim.
    trim_history(session_id)


def set_container_id(session_id: str, container_id: str) -> None:
    """Set the container ID for a session (after first API call).

    Args:
        session_id: Session identifier.
        container_id: Anthropic container ID.
    """
    session = _sessions.get(session_id)
    if session:
        session.container_id = container_id


def _extract_text_from_history(messages: list[dict]) -> str:
    """Convert history messages to readable text for summarization.

    Args:
        messages: List of message dicts with role and content.

    Returns:
        Formatted conversation text.
    """
    lines = []
    for msg in messages:
        role = msg.get("role", "unknown")
        content = msg.get("content", "")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            # Extract text from content blocks
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text", ""))
                elif hasattr(block, "text"):
                    parts.append(block.text)
            text = " ".join(parts)
        else:
            text = str(content)
        lines.append(f"{role}: {text[:500]}")
    return "\n".join(lines)


def _summarize_messages(messages: list[dict], existing_summary: Optional[str] = None) -> str:
    """Call Haiku to summarize conversation messages.

    Args:
        messages: Messages to summarize.
        existing_summary: Previous summary to incorporate.

    Returns:
        Summary string.
    """
    conversation_text = sanitize_summary(_extract_text_from_history(messages))

    user_content = ""
    if existing_summary:
        user_content += f"Previous conversation summary:\n{existing_summary}\n\n"
    user_content += f"New conversation to summarize:\n{conversation_text}"

    try:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        response = client.messages.create(
            model=MODEL_HAIKU,
            max_tokens=300,
            system=_SUMMARY_PROMPT,
            messages=[{"role": "user", "content": user_content}],
        )
        summary = sanitize_summary(response.content[0].text)
        logger.info("SUMMARY_INPUT", extra={
            "input_messages": len(messages),
            "conversation_text": conversation_text,
            "had_existing_summary": bool(existing_summary),
        })
        logger.info("SUMMARY_OUTPUT", extra={
            "summary": summary,
            "summary_length": len(summary),
        })
        return summary
    except Exception as e:
        logger.error("SUMMARY_FAILED", extra={"error": str(e)})
        # Fallback: keep the existing summary if summarization fails
        return existing_summary or ""


_MEMORY_TOOL = {
    "name": "extract_session_memory",
    "description": (
        "Extract structured clinical investigation context. "
        "Anything not captured here is lost forever."
    ),
    "input_schema": {
        "type": "object",
        "required": [
            "investigation_path", "current_cohort",
            "current_filters_sql", "findings", "trajectory",
        ],
        "properties": {
            "investigation_path": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Ordered steps: 'Clinical question → key result with number'. "
                    "Only include steps where data was queried and returned."
                ),
            },
            "current_cohort": {
                "type": "string",
                "description": (
                    "Who are we looking at RIGHT NOW? Include study, "
                    "all active filters, and count."
                ),
            },
            "current_filters_sql": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Active SQL WHERE conditions that define the cohort.",
            },
            "findings": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Specific clinical observations WITH numbers and subject IDs. "
                    "Never round or generalize."
                ),
            },
            "trajectory": {
                "type": "string",
                "description": "What is the user investigating and what will they likely ask next?",
            },
        },
    },
}


def _extract_clinical_context(
    messages: list[dict],
    existing_context: Optional[dict],
    last_sql: Optional[str],
    last_columns: Optional[list],
    last_row_count: Optional[int],
) -> Optional[dict]:
    """Extract structured clinical context via Sonnet tool call.

    Filters out noise/confirmation messages, then uses forced tool calling
    to extract investigation state. Merges with deterministic data.

    Falls back to None on failure (text summary still available).
    """
    # Filter to signal messages only
    signal_types = {"clinical_query", "data_query", "assertion", "refinement", None}
    filtered = []
    for msg in messages:
        if msg.get("role") == "user":
            if msg.get("msg_type", None) not in signal_types:
                continue
        filtered.append(msg)

    if not filtered:
        return existing_context

    # Build conversation text for extraction
    lines = []
    for msg in filtered:
        role = msg.get("role", "")
        content = msg.get("content", "")
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text", ""))
            content = " ".join(parts)
        lines.append(f"{role}: {str(content)[:300]}")
    conversation_text = "\n".join(lines)

    # Build existing context block for merging
    existing_block = ""
    if existing_context:
        ctx_parts = []
        if existing_context.get("investigation_path"):
            ctx_parts.append("Steps: " + "; ".join(existing_context["investigation_path"]))
        if existing_context.get("current_cohort"):
            ctx_parts.append(f"Cohort: {existing_context['current_cohort']}")
        if existing_context.get("current_filters_sql"):
            ctx_parts.append("Filters: " + ", ".join(existing_context["current_filters_sql"]))
        if existing_context.get("findings"):
            ctx_parts.append("Findings: " + "; ".join(existing_context["findings"]))
        if existing_context.get("trajectory"):
            ctx_parts.append(f"Direction: {existing_context['trajectory']}")
        existing_block = (
            "EXISTING CONTEXT (preserve all prior findings, merge new turns into it):\n"
            + "\n".join(ctx_parts) + "\n\n"
        )

    prompt = (
        f"{existing_block}"
        "Extract the clinical investigation context from this conversation.\n"
        "Rules:\n"
        "- A 'step' is ONLY when user asked a clinical question AND got data back\n"
        "- Skip confirmations ('yes', 'run it'), display commands, meta-comments\n"
        "- Preserve EXACT numbers, subject IDs, drug names — never round\n"
        "- If user corrected a filter, reflect the corrected version\n"
        "- MERGE new findings with the existing context above. Do NOT discard prior steps or findings.\n\n"
        f"New conversation turns:\n{conversation_text}"
    )

    try:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        resp = client.messages.create(
            model=MODEL_SONNET,
            max_tokens=500,
            tools=[_MEMORY_TOOL],
            tool_choice={"type": "tool", "name": "extract_session_memory"},
            messages=[{"role": "user", "content": prompt}],
        )

        # Extract tool input from response
        for block in resp.content:
            if hasattr(block, "input"):
                context = block.input
                # Merge deterministic state
                context["last_sql"] = last_sql
                context["last_columns"] = last_columns
                context["last_row_count"] = last_row_count
                logger.info("CLINICAL_CONTEXT_EXTRACTED", extra={
                    "steps": len(context.get("investigation_path", [])),
                    "cohort": context.get("current_cohort", "")[:100],
                })
                return context

        logger.warning("CLINICAL_CONTEXT_NO_TOOL_OUTPUT")
        return existing_context

    except Exception as e:
        logger.error("CLINICAL_CONTEXT_FAILED", extra={"error": str(e)})
        return existing_context


def trim_history(session_id: str) -> None:
    """Summarize older messages then trim, preserving context.

    When turn_count exceeds MAX_HISTORY_TURNS:
    1. Summarize the messages that will be removed
    2. Store the summary on the session
    3. Keep only the last 3 exchanges

    Args:
        session_id: Session identifier.
    """
    session = _sessions.get(session_id)
    if session is None or session.turn_count <= MAX_HISTORY_TURNS:
        return

    # Keep last 6 items (3 user + 3 assistant pairs)
    keep = 6
    if len(session.history) <= keep:
        return

    # Messages that will be removed
    messages_to_summarize = session.history[:-keep]

    # Structured clinical context extraction (primary)
    session.clinical_context = _extract_clinical_context(
        messages_to_summarize,
        existing_context=session.clinical_context,
        last_sql=session.last_sql,
        last_columns=session.last_columns,
        last_row_count=session.last_row_count,
    )

    # Text summary as fallback
    session.conversation_summary = _summarize_messages(
        messages_to_summarize, session.conversation_summary
    )

    trimmed = len(messages_to_summarize)
    session.history = session.history[-keep:]

    logger.info("HISTORY_TRIMMED", extra={
        "session_id": session_id,
        "trimmed_messages": trimmed,
        "kept_messages": len(session.history),
        "has_summary": bool(session.conversation_summary),
    })


# ── Study value preload ──

# Columns with sample_values in YAML — cheap flags where coding varies per study
_PRELOAD_COLUMNS = [
    ("RPT_AE", "aesev"),
    ("RPT_AE", "aeser"),
    ("RPT_AE", "aeout"),
    ("RPT_AE", "aeongo"),
    ("RPT_LAB_INFORMATION", "lbstat"),
    ("RPT_LAB_INFORMATION", "lbblfl"),
    ("RPT_LAB_INFORMATION", "lbnrind"),
    ("RPT_EG", "egstat"),
    ("RPT_EG", "egblfl"),
    ("RPT_EG", "egclsig"),
    ("RPT_VS", "vsstat"),
    ("RPT_VS", "vsblfl"),
    ("RPT_VS", "vsclsig"),
    ("RPT_RS", "rsstat"),
    ("RPT_RS", "rsblfl"),
    ("RPT_RS", "rsdrvfl"),
    ("RPT_RS", "rsacptfl"),
    ("RPT_AE_SEV_GRADE", "aesev"),
    ("RPT_AE_SEV_GRADE", "aeser"),
    ("RPT_AE_SEV_GRADE", "faorres"),
    ("RPT_MH", "mhongo"),
    ("RPT_SUBJECT_DETAIL", "arm"),
    ("RPT_SUBJECT_DETAIL", "gender"),
    ("RPT_AE", "aerelnst"),
]


def preload_study_values(session_id: str) -> None:
    """Preload distinct values for key filter columns at session start.

    Uses a DEDICATED connection (not from the shared pool) to avoid
    pool contention. Runs all queries sequentially on one connection.
    Shared pool stays 100% available for user queries.
    """
    import psycopg2
    import psycopg2.extras
    from backend.config import (
        POSTGRES_HOST, POSTGRES_PORT, POSTGRES_DB, POSTGRES_USER,
        POSTGRES_PASSWORD, POSTGRES_SSLMODE, POSTGRES_SSLROOTCERT,
        DB_QUERY_TIMEOUT_SECONDS,
    )

    session = _sessions.get(session_id)
    if not session or not session.study_id:
        return

    study_id = session.study_id
    if study_id in session.study_values:
        return  # already loaded for this study

    values = {}
    conn = None
    try:
        conn = psycopg2.connect(
            host=POSTGRES_HOST, port=POSTGRES_PORT, dbname=POSTGRES_DB,
            user=POSTGRES_USER, password=POSTGRES_PASSWORD,
            sslmode=POSTGRES_SSLMODE, sslrootcert=POSTGRES_SSLROOTCERT,
            options=f"-c statement_timeout={DB_QUERY_TIMEOUT_SECONDS * 1000} -c search_path=cqs,public",
        )
        conn.set_session(readonly=True, autocommit=True)

        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            for table, column in _PRELOAD_COLUMNS:
                key = f"{table}.{column}"
                try:
                    cur.execute(
                        f"SELECT DISTINCT {column} FROM {table} "
                        f"WHERE studyid=%s AND access_type='blind' "
                        f"AND {column} IS NOT NULL LIMIT 30",
                        (study_id,),
                    )
                    rows = cur.fetchall()
                    vals = [str(list(r.values())[0]) for r in rows if list(r.values())[0]]
                    if vals:
                        values[key] = vals
                except Exception as e:
                    logger.warning("PRELOAD_COLUMN_FAILED", extra={"key": key, "error": str(e)})
    except Exception as e:
        logger.error("PRELOAD_CONNECTION_FAILED", extra={"error": str(e)})
    finally:
        if conn and not conn.closed:
            conn.close()

    session.study_values[study_id] = values
    logger.info("STUDY_VALUES_PRELOADED", extra={
        "session_id": session_id,
        "study_id": study_id,
        "columns_loaded": len(values),
    })


def warm_up_container(session_id: str) -> None:
    """Pre-initialize the Skills container with the real schema file.

    Does the same irreversible setup as the first real query:
    creates the container AND mounts the schema file. The first real
    query then skips container_upload because schema_loaded_in_container
    is already True.

    Optimization only — if this fails, the first real query does normal setup.
    Session creation never fails because of warm-up failure.
    """
    from backend.services import skill_runner
    from backend.services.file_registry import resolve_file_id
    from backend.config import MODEL_SONNET, BETAS_ALL

    session = _sessions.get(session_id)
    if not session:
        return
    if session.container_id and session.schema_loaded_in_container:
        return  # already warmed up

    file_id = resolve_file_id(session.account_id, session.study_id)
    if not file_id:
        return

    try:
        client = skill_runner._get_client()
        container_spec = skill_runner._build_container_spec(session, "query")

        # Same content shape as a real first query: container_upload + text
        response = client.beta.messages.create(
            model=MODEL_SONNET,
            max_tokens=800,  # Skills+code_execution uses ~557 tokens to process schema
            system=[{"type": "text", "text": "Respond with OK."}],
            betas=BETAS_ALL,
            container=container_spec,
            tools=[{"type": "code_execution_20250825", "name": "code_execution"}],
            messages=[{
                "role": "user",
                "content": [
                    {"type": "container_upload", "file_id": file_id},
                    {"type": "text", "text": "Initialize and acknowledge."},
                ],
            }],
        )

        # Truth after side effect: set flags only on success
        container_id = getattr(response.container, 'id', None) if response.container else None
        if container_id:
            session.container_id = container_id
            session.schema_loaded_in_container = True
            logger.info("CONTAINER_WARMED_UP", extra={
                "session_id": session_id,
                "container_id": container_id,
                "tokens_used": getattr(response.usage, 'output_tokens', None),
                "stop_reason": response.stop_reason,
            })
        else:
            logger.warning("CONTAINER_WARMUP_NO_ID", extra={
                "session_id": session_id,
                "has_container": response.container is not None,
                "stop_reason": response.stop_reason,
            })
    except Exception as e:
        # Warm-up failed — leave flags unset, first real query handles setup
        logger.warning("CONTAINER_WARMUP_FAILED", extra={"error": str(e)})


def clear_session(session_id: str) -> None:
    """Remove a session entirely.

    Args:
        session_id: Session identifier.
    """
    if session_id in _sessions:
        del _sessions[session_id]
        logger.info("Session cleared", extra={"session_id": session_id})
