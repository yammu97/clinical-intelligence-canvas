"""
Pydantic v2 models for all API request and response types.
"""

from dataclasses import dataclass, field
from typing import Any, Optional
from datetime import datetime
from enum import Enum
from pydantic import BaseModel, Field


# ── Enums ──

class Persona(str, Enum):
    """Chat persona for response formatting."""
    TECHNICAL = "technical"
    NON_TECHNICAL = "non_technical"


class GoalType(str, Enum):
    """Structured intent types for the agent loop."""
    GREETING = "greeting"
    SCHEMA_QUESTION = "schema_question"
    DATA_QUERY = "data_query"
    CLARIFICATION_NEEDED = "clarification_needed"
    REFINEMENT = "refinement"
    DISPLAY_TOGGLE = "display_toggle"
    ASSERTION = "assertion"
    NOISE = "noise"
    CONFIRMATION = "confirmation"
    VISUAL_REFINEMENT = "visual_refinement"


@dataclass
class Goal:
    """Structured interpretation of a user message."""
    type: GoalType
    entities: list[str] = field(default_factory=list)
    constraints: dict[str, str] = field(default_factory=dict)
    raw_message: str = ""


@dataclass
class StepResult:
    """Output from executing a single agent step."""
    success: bool
    data: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None


# ── Execution Contract Types ──

@dataclass
class AgentPlan:
    """Model-proposed execution intent. Parsed from tool output."""
    requested_mode: str = "confirmed_detail"  # auto_summary | confirmed_detail | clarify
    next_actions: list[str] = field(default_factory=list)


@dataclass
class ResultProfile:
    """Deterministic analysis of query results. Built after execution."""
    row_count: int = 0
    has_phi: bool = False
    has_identifier_like_fields: bool = False
    shape: str = "unknown"  # kpi | aggregate_table | trend | subject_listing | mixed
    chartable: bool = False


@dataclass
class ExecutionContract:
    """Resolved execution policy. Output of ExecutionPolicyResolver."""
    execution_mode: str = "confirmed_detail"  # auto_summary | confirmed_detail
    granularity: str = "detail"  # summary | detail
    sensitivity: str = "review_required"  # safe | review_required
    transparency_copy: Optional[str] = None
    next_actions: list[str] = field(default_factory=list)



# ── Admin ──

class UploadResponse(BaseModel):
    """Response from POST /admin/upload."""
    file_id: str
    account_id: str
    study_id: Optional[str] = None
    filename: str


class RegistryEntry(BaseModel):
    """A single file entry in the registry."""
    file_id: str
    filename: str
    uploaded_at: str


class StudyRegistry(BaseModel):
    """Study-level registry for an account."""
    file_id: str
    filename: str
    uploaded_at: str


class AccountRegistry(BaseModel):
    """Account-level registry entry."""
    file_id: str
    filename: str
    uploaded_at: str
    studies: dict[str, StudyRegistry] = Field(default_factory=dict)


class RegistryResponse(BaseModel):
    """Response from GET /admin/registry."""
    accounts: dict[str, AccountRegistry] = Field(default_factory=dict)


# ── Chat ──

class NewSessionRequest(BaseModel):
    """Request body for POST /chat/session/new."""
    account_id: str = Field(..., pattern=r'^[\w\-]+$', max_length=100)
    study_id: Optional[str] = Field(None, pattern=r'^[\w\-]+$', max_length=100)


class NewSessionResponse(BaseModel):
    """Response from POST /chat/session/new."""
    session_id: str


class ChatMessageRequest(BaseModel):
    """Request body for POST /chat/message."""
    session_id: str = Field(..., pattern=r'^[0-9a-f\-]{36}$')
    message: str = Field(..., max_length=10000)
    persona: Persona = Persona.NON_TECHNICAL


class ChatMessageResponse(BaseModel):
    """Response from POST /chat/message."""
    response: str
    sql: Optional[str] = None
    phi_warning: Optional[list[str]] = None
    session_id: str
    awaiting_confirmation: bool = False
    executed_results: Optional[list[dict]] = None
    truncated: bool = False
    followup_response: Optional[str] = None
    followup_sql: Optional[str] = None
    followup_awaiting_confirmation: bool = False
    visual_config: Optional[dict] = None
    total_count: Optional[int] = None
    log_id: Optional[str] = None
    execution_mode: Optional[str] = None       # auto_summary | confirmed_detail
    granularity: Optional[str] = None           # summary | detail
    transparency_copy: Optional[str] = None
    next_actions: Optional[list[str]] = None


# ── Internal ──

class SessionState(BaseModel):
    """Internal session state (not exposed via API)."""
    session_id: str
    container_id: Optional[str] = None
    schema_loaded_in_container: bool = False  # True only after container_upload with file_id
    account_id: str
    study_id: Optional[str] = None
    history: list[dict] = Field(default_factory=list)
    last_sql: Optional[str] = None
    last_sql_question: Optional[str] = None  # The question that produced last_sql
    last_columns: Optional[list] = None
    last_row_count: Optional[int] = None
    last_executed_results: Optional[list] = None
    last_truncated: bool = False
    last_visual_config: Optional[dict] = None
    turn_count: int = 0
    conversation_summary: Optional[str] = None
    clinical_context: Optional[dict] = None
    pending_confirmation: Optional[dict] = None
    study_values: dict = Field(default_factory=dict)       # {study_id: {table.col: [values]}}
    exploration_cache: dict = Field(default_factory=dict)   # {(study_id, sql_hash): result}
