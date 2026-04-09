"""Tests for agent_loop orchestrator."""

import json

import pytest
from unittest.mock import MagicMock, patch, call

from backend.services import skill_runner, session_manager, agent_loop
from backend.services.agent_loop import (
    interpret_goal,
    _run_turn_a,
    _run_turn_b,
    run,
)
from backend.models.schemas import (
    Goal,
    GoalType,
    Persona,
    StepResult,
)


@pytest.fixture(autouse=True)
def reset_state():
    """Reset singletons between tests."""
    skill_runner._client = None
    session_manager._sessions.clear()
    yield
    session_manager._sessions.clear()
    skill_runner._client = None


def _make_mock_response(text: str, container_id: str = "cntr_test"):
    """Helper to build a mock API response."""
    mock_resp = MagicMock()
    mock_text_block = MagicMock()
    mock_text_block.text = text
    mock_text_block.type = "text"
    mock_resp.content = [mock_text_block]
    mock_resp.stop_reason = "end_turn"
    mock_resp.container = MagicMock()
    mock_resp.container.id = container_id
    return mock_resp


def _make_session(last_sql=None, study_id=None):
    """Helper: create session and optionally set last_sql."""
    sid = session_manager.create_session("acme", study_id=study_id)
    if last_sql:
        session = session_manager.get_session(sid)
        session.last_sql = last_sql
    return sid


# ── Goal interpretation tests ──


@pytest.mark.parametrize("msg", ["hi", "hello", "thanks", "bye", "wassup"])
def test_interpret_goal_greeting_exact(msg):
    """Exact greeting phrases classified without LLM call."""
    sid = _make_session()
    session = session_manager.get_session(sid)
    goal = interpret_goal(msg, session)
    assert goal.type == GoalType.GREETING


@pytest.mark.parametrize("msg", [
    "hey thanks for the help",
    "hi there good morning",
])
def test_interpret_goal_greeting_word_heuristic(msg):
    """Compound greetings detected by word heuristic."""
    sid = _make_session()
    session = session_manager.get_session(sid)
    goal = interpret_goal(msg, session)
    assert goal.type == GoalType.GREETING


def test_interpret_goal_refinement():
    """Refinement detected when last_sql + modification words present."""
    sid = _make_session(last_sql="SELECT aeterm FROM rpt_ae")
    session = session_manager.get_session(sid)
    goal = interpret_goal("filter by grade 3 only", session)
    assert goal.type == GoalType.REFINEMENT


def test_interpret_goal_no_refinement_without_last_sql():
    """No refinement without prior SQL, even with modification words."""
    sid = _make_session()
    session = session_manager.get_session(sid)
    goal = interpret_goal("filter by grade 3", session)
    assert goal.type != GoalType.REFINEMENT


@pytest.mark.parametrize("msg", [
    "what columns exist in AE",
    "what tables are available",
    "what does AETERM mean",
    "how is the ECG data structured",
    "describe the schema",
])
def test_interpret_goal_schema_question(msg):
    """Schema questions detected by pattern matching."""
    sid = _make_session()
    session = session_manager.get_session(sid)
    goal = interpret_goal(msg, session)
    assert goal.type == GoalType.SCHEMA_QUESTION


@pytest.mark.parametrize("msg", [
    "list adverse events",
    "show me the patients",
    "count studies",
    "heart rate data",
])
def test_interpret_goal_data_query(msg):
    """Data queries detected by query word signals."""
    sid = _make_session()
    session = session_manager.get_session(sid)
    goal = interpret_goal(msg, session)
    assert goal.type == GoalType.DATA_QUERY


@patch.object(skill_runner, "_get_client")
def test_interpret_goal_llm_fallback(mock_get_client):
    """Ambiguous message falls back to Sonnet LLM interpretation."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    mock_resp = MagicMock()
    mock_resp.content = [MagicMock(
        text='{"type": "data_query", "entities": ["blood pressure"], "constraints": {}}'
    )]
    mock_client.messages.create.return_value = mock_resp

    sid = _make_session()
    session = session_manager.get_session(sid)
    goal = interpret_goal("what about the BP readings", session)
    assert goal.type == GoalType.DATA_QUERY
    assert "blood pressure" in goal.entities


@patch.object(skill_runner, "_get_client")
def test_interpret_goal_llm_error_defaults_to_data_query(mock_get_client):
    """LLM failure defaults to DATA_QUERY (safe fallback)."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client
    mock_client.messages.create.side_effect = Exception("API error")

    sid = _make_session()
    session = session_manager.get_session(sid)
    goal = interpret_goal("something ambiguous", session)
    assert goal.type == GoalType.DATA_QUERY


# ── Full agent loop tests ──


@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
def test_run_greeting_passthrough(mock_resolve, mock_get_client):
    """Greeting flows through agent loop without evaluation."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client
    mock_client.beta.messages.create.return_value = _make_mock_response(
        "Hello! What clinical data would you like to explore?"
    )

    sid = _make_session()
    result = run(sid, "hi")
    assert "hello" in result["response"].lower() or "what" in result["response"].lower()
    assert result["sql"] is None
    assert result["awaiting_confirmation"] is False



@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
@patch("backend.services.skill_runner.db_executor")
def test_run_confirmation_turn_b(mock_db, mock_resolve, mock_get_client):
    """Confirmation message triggers Turn B execution."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    mock_db.execute_query.return_value = ([{"aeterm": "Headache"}], False)

    # Summarizer calls
    mock_client.messages.create.return_value = MagicMock(
        content=[MagicMock(text="1 adverse event found: Headache.")]
    )

    sid = _make_session(last_sql="SELECT aeterm FROM rpt_ae")
    result = run(sid, "yes")
    assert result["executed_results"] is not None
    assert len(result["executed_results"]) == 1


def test_run_invalid_session():
    """Invalid session raises ValueError."""
    with pytest.raises(ValueError, match="Session not found"):
        run("nonexistent", "test")


def test_run_returns_compatible_dict_shape():
    """Return dict has all keys expected by ChatMessageResponse."""
    expected_keys = {
        "response", "sql", "phi_warning", "executed_results",
        "truncated", "awaiting_confirmation",
    }
    # Greeting path returns the shape from run_chat_turn
    with patch.object(skill_runner, "_get_client") as mock_gc, \
         patch("backend.services.skill_runner.resolve_file_id", return_value="file_test"):
        mock_client = MagicMock()
        mock_gc.return_value = mock_client
        mock_client.beta.messages.create.return_value = _make_mock_response("Hello!")

        sid = _make_session()
        result = run(sid, "hi")
        # All expected keys must be present
        for key in expected_keys:
            assert key in result, f"Missing key: {key}"


