"""
Chat router: session management and message handling.
"""

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException

from backend.models.schemas import (
    NewSessionRequest,
    NewSessionResponse,
    ChatMessageRequest,
    ChatMessageResponse,
    Persona,
)
from pydantic import BaseModel, Field
from backend.services.session_manager import create_session, get_session, preload_study_values, warm_up_container
from backend.services.file_registry import get_registry
from backend.services.agent_loop import run as run_agent_loop
from backend.services import db_executor, feedback_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["chat"])


@router.get("/studies")
def get_studies(account_id: str) -> dict:
    """Return study IDs for an account.

    If the account has explicit study-level schema registrations, use those.
    Otherwise fall back to distinct studies from the database.
    """
    try:
        registry = get_registry()
        account = registry.get("accounts", {}).get(account_id)
        if account is None:
            raise HTTPException(status_code=404, detail="Account not found")

        registered_studies = sorted(account.get("studies", {}).keys())
        if registered_studies:
            return {"studies": registered_studies}

        sql = (
            "SELECT DISTINCT studyid "
            "FROM RPT_STUDY_DETAIL "
            "WHERE access_type = 'blind' "
            "ORDER BY studyid"
        )
        rows, _ = db_executor.execute_query(sql)
        return {"studies": [row["studyid"] for row in rows if row.get("studyid")]}
    except Exception as e:
        logger.error("GET_STUDIES_FAILED", extra={"error": str(e)})
        raise HTTPException(status_code=503, detail="Unable to load studies. Please try again.")


@router.post("/session/new", response_model=NewSessionResponse)
def new_session(req: NewSessionRequest) -> NewSessionResponse:
    """Create a new chat session for an account/study.

    Args:
        req: Contains account_id and optional study_id.

    Returns:
        NewSessionResponse with session_id.
    """
    session_id = create_session(req.account_id, req.study_id)
    logger.info(
        "New session",
        extra={"session_id": session_id, "account_id": req.account_id},
    )
    # Preload study-specific filter values (23 parallel queries, ~1-2s)
    preload_study_values(session_id)
    warm_up_container(session_id)
    return NewSessionResponse(session_id=session_id)


@router.post("/message", response_model=ChatMessageResponse)
def send_message(req: ChatMessageRequest) -> ChatMessageResponse:
    """Send a message in an active chat session.

    Routes through agent_loop for full pipeline:
    interpret → plan → execute → evaluate → respond.

    Args:
        req: Contains session_id, message, and persona.

    Returns:
        ChatMessageResponse with response text, optional SQL, PHI warnings.
    """
    session = get_session(req.session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        result = run_agent_loop(req.session_id, req.message, req.persona)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Chat turn failed", extra={"error": str(e), "session_id": req.session_id})
        raise HTTPException(status_code=500, detail="Internal error processing message")

    # Log turn for feedback collection
    log_id = feedback_store.log_turn(
        req.session_id, session.study_id or "", req.message, result,
    )

    return ChatMessageResponse(
        response=result["response"],
        sql=result.get("sql"),
        phi_warning=result.get("phi_warning"),
        session_id=req.session_id,
        awaiting_confirmation=result.get("awaiting_confirmation", False),
        executed_results=result.get("executed_results"),
        truncated=result.get("truncated", False),
        followup_response=result.get("followup_response"),
        followup_sql=result.get("followup_sql"),
        followup_awaiting_confirmation=result.get("followup_awaiting_confirmation", False),
        visual_config=result.get("visual_config"),
        total_count=result.get("total_count"),
        log_id=log_id,
        execution_mode=result.get("execution_mode"),
        granularity=result.get("granularity"),
        transparency_copy=result.get("transparency_copy"),
        next_actions=result.get("next_actions"),
    )


class FeedbackRequest(BaseModel):
    log_id: str
    rating: str = Field(..., pattern=r'^(up|down)$')
    correction: Optional[str] = None


@router.post("/feedback")
def submit_feedback(req: FeedbackRequest) -> dict:
    """Record user feedback (thumbs up/down) for a chat turn."""
    updated = feedback_store.log_feedback(req.log_id, req.rating, req.correction)
    if not updated:
        raise HTTPException(status_code=404, detail="Log entry not found")
    return {"status": "ok"}
