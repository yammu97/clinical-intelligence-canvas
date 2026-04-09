"""Tests for skill_runner service."""

import pytest
from unittest.mock import MagicMock, patch

import anthropic

from backend.services import skill_runner, session_manager
from backend.services.guardrail import GuardrailError
from backend.models.schemas import Persona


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


def test_extract_sql():
    """Extract SQL from tagged response."""
    text = "Here is the query:\n<sql>SELECT * FROM rpt_ae</sql>\nDone."
    assert skill_runner._extract_sql(text) == "SELECT * FROM rpt_ae"


def test_extract_sql_none():
    """No SQL tags returns None."""
    assert skill_runner._extract_sql("No SQL here") is None


def test_extract_sql_multiline():
    """Extract multi-line SQL."""
    text = "<sql>\nSELECT\n  aeterm\nFROM rpt_ae\nWHERE aesev = 'SEVERE'\n</sql>"
    sql = skill_runner._extract_sql(text)
    assert "SELECT" in sql
    assert "rpt_ae" in sql


@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
@patch("backend.services.skill_runner.db_executor")
def test_run_chat_turn_schema_question(mock_db, mock_resolve, mock_get_client):
    """Schema question returns response without SQL."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    resp = _make_mock_response("The schema has 22 tables including RPT_AE.")
    mock_client.beta.messages.create.return_value = resp

    sid = session_manager.create_session("acme")
    result = skill_runner.run_chat_turn(sid, "How many tables?")

    assert "22" in result["response"]
    assert result["sql"] is None
    assert result["phi_warning"] is None


@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
@patch("backend.services.skill_runner.db_executor")
def test_run_chat_turn_with_sql(mock_db, mock_resolve, mock_get_client):
    """Query generating SQL passes through guardrail and returns SQL."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    resp = _make_mock_response(
        "Here is your query:\n<sql>SELECT aeterm, aesev FROM rpt_ae</sql>"
    )
    mock_client.beta.messages.create.return_value = resp
    mock_db.execute_query.return_value = ([{"aeterm": "Headache"}], False)

    sid = session_manager.create_session("acme")
    result = skill_runner.run_chat_turn(sid, "List adverse events")

    assert result["sql"] == "SELECT aeterm, aesev FROM rpt_ae"
    assert result["phi_warning"] is None


@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
@patch("backend.services.skill_runner.db_executor")
def test_run_chat_turn_phi_warning(mock_db, mock_resolve, mock_get_client):
    """Query with PHI columns returns phi_warning."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    resp = _make_mock_response(
        "<sql>SELECT usubjid, brthdtc FROM rpt_ae</sql>"
    )
    mock_client.beta.messages.create.return_value = resp
    mock_db.execute_query.return_value = ([], False)

    sid = session_manager.create_session("acme")
    result = skill_runner.run_chat_turn(sid, "Show subject IDs")

    assert result["phi_warning"] is not None
    assert "USUBJID" in result["phi_warning"]


@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
def test_run_chat_turn_blocked_sql(mock_resolve, mock_get_client):
    """Dangerous SQL is blocked by guardrail."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    resp = _make_mock_response("<sql>DELETE FROM rpt_ae</sql>")
    mock_client.beta.messages.create.return_value = resp

    sid = session_manager.create_session("acme")
    result = skill_runner.run_chat_turn(sid, "Delete all AEs")

    assert "blocked" in result["response"].lower()
    assert result["sql"] is None


def test_run_chat_turn_invalid_session():
    """Invalid session raises ValueError."""
    with pytest.raises(ValueError, match="Session not found"):
        skill_runner.run_chat_turn("nonexistent", "test")


@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value=None)
def test_run_chat_turn_no_file(mock_resolve, mock_get_client):
    """Missing file_id raises ValueError."""
    sid = session_manager.create_session("acme")
    with pytest.raises(ValueError, match="No schema file"):
        skill_runner.run_chat_turn(sid, "test")


# --- Fix 4: Greeting detection with regex ---

@pytest.mark.parametrize("msg,expected", [
    ("wassup!!! :-)", "general"),
    ("WASSUP", "general"),
    ("see ya!!!", "general"),
    ("im out", "general"),
    ("peace", "general"),
    ("gotta go", "general"),
    ("later", "general"),
    ("hi!", "general"),
    ("hello...", "general"),
    ("what studies do you have?", "query"),
    ("list adverse events", "query"),
])
def test_classify_intent_greetings(msg, expected):
    """Greeting detection handles emoticons and expanded phrases."""
    assert skill_runner._classify_intent(msg) == expected


# --- Stage 2: word heuristic for compound greetings ---

@pytest.mark.parametrize("msg,expected", [
    ("hey thanks for the help earlier", "general"),
    ("hi there good to be back", "general"),
    ("hey show me the studies", "query"),  # "show" + "studies" = query words
    ("thanks but list the patients", "query"),  # query words block
])
def test_classify_intent_stage2_heuristic(msg, expected):
    """Stage 2 word heuristic catches compound greetings."""
    assert skill_runner._classify_intent(msg) == expected


# --- Stage 3: Haiku fallback for ambiguous messages ---

@patch.object(skill_runner, "_get_client")
def test_classify_intent_stage3_haiku_greeting(mock_get_client):
    """Stage 3 calls Haiku for ambiguous short messages."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client
    mock_resp = MagicMock()
    mock_resp.content = [MagicMock(text="greeting")]
    mock_client.messages.create.return_value = mock_resp

    result = skill_runner._classify_intent("appreciate your work on this")
    assert result == "general"
    mock_client.messages.create.assert_called_once()


@patch.object(skill_runner, "_get_client")
def test_classify_intent_long_message_skips_haiku(mock_get_client):
    """Messages over 12 words skip Haiku and go straight to query."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    long_msg = "I want to see the average heart rate for all patients in the Alpha 33 study after first dose"
    result = skill_runner._classify_intent(long_msg)
    assert result == "query"
    mock_client.messages.create.assert_not_called()


# --- Fix 2: SQL stripping for non-technical persona ---

@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
@patch("backend.services.skill_runner.db_executor")
def test_sql_stripped_for_non_technical(mock_db, mock_resolve, mock_get_client):
    """Non-technical persona should not see SQL in response text."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    resp = _make_mock_response(
        "I'll look up the studies.\n<sql>SELECT study_id FROM rpt_study</sql>\nThis will show all studies."
    )
    mock_client.beta.messages.create.return_value = resp

    sid = session_manager.create_session("acme")
    result = skill_runner.run_chat_turn(sid, "What studies?", Persona.NON_TECHNICAL)

    assert "<sql>" not in result["response"]
    assert "SELECT" not in result["response"]
    assert result["sql"] == "SELECT study_id FROM rpt_study"
    assert "studies" in result["response"].lower()


@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
@patch("backend.services.skill_runner.db_executor")
def test_sql_kept_for_technical(mock_db, mock_resolve, mock_get_client):
    """Technical persona should still see SQL in response text."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    resp = _make_mock_response(
        "<sql>SELECT study_id FROM rpt_study</sql>"
    )
    mock_client.beta.messages.create.return_value = resp

    sid = session_manager.create_session("acme")
    result = skill_runner.run_chat_turn(sid, "What studies?", Persona.TECHNICAL)

    assert "<sql>" in result["response"]
    assert result["sql"] == "SELECT study_id FROM rpt_study"



def test_get_last_user_question():
    """Extracts user question, skipping confirmation messages."""
    sid = session_manager.create_session("acme")
    session = session_manager.get_session(sid)
    session.history = [
        {"role": "user", "content": "What studies do you have?"},
        {"role": "assistant", "content": [{"type": "text", "text": "SQL here"}]},
        {"role": "user", "content": "yes"},
        {"role": "assistant", "content": [{"type": "text", "text": "Results"}]},
    ]
    assert skill_runner._get_last_user_question(session) == "What studies do you have?"


def test_get_last_user_question_skips_confirmation_with_punctuation():
    """Confirmation messages with trailing punctuation are still skipped."""
    sid = session_manager.create_session("acme")
    session = session_manager.get_session(sid)
    session.history = [
        {"role": "user", "content": "Show me adverse events"},
        {"role": "assistant", "content": [{"type": "text", "text": "SQL here"}]},
        {"role": "user", "content": "yes!"},
        {"role": "assistant", "content": [{"type": "text", "text": "Results"}]},
    ]
    assert skill_runner._get_last_user_question(session) == "Show me adverse events"


# --- Backtick SQL extraction ---

def test_extract_sql_backtick():
    """Extract SQL from backtick fenced block as fallback."""
    text = "Here is the query:\n```sql\nSELECT * FROM rpt_ae\n```\nDone."
    assert skill_runner._extract_sql(text) == "SELECT * FROM rpt_ae"


def test_extract_sql_tags_take_precedence():
    """<sql> tags take precedence over backtick blocks."""
    text = "<sql>SELECT 1</sql>\n```sql\nSELECT 2\n```"
    assert skill_runner._extract_sql(text) == "SELECT 1"


def test_extract_sql_empty_tags_return_none():
    """Empty <sql> tags return None via strip() or None."""
    assert skill_runner._extract_sql("<sql>  </sql>") is None


@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
@patch("backend.services.skill_runner.db_executor")
def test_backtick_sql_stripped_for_non_technical(mock_db, mock_resolve, mock_get_client):
    """Backtick-fenced SQL is stripped from non-technical response."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    resp = _make_mock_response(
        "I'll look that up.\n```sql\nSELECT study_id FROM rpt_study\n```\nShall I go ahead?"
    )
    mock_client.beta.messages.create.return_value = resp

    sid = session_manager.create_session("acme")
    result = skill_runner.run_chat_turn(sid, "What studies?", Persona.NON_TECHNICAL)

    assert "```" not in result["response"]
    assert "SELECT" not in result["response"]
    assert result["sql"] == "SELECT study_id FROM rpt_study"


# --- API 500 retry ---

@patch("backend.services.skill_runner.time")
@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
@patch("backend.services.skill_runner.db_executor")
def test_api_500_retry_succeeds(mock_db, mock_resolve, mock_get_client, mock_time):
    """API 500 on first attempt succeeds on retry."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    error_500 = anthropic.APIError(
        message="Internal Server Error",
        request=MagicMock(),
        body=None,
    )
    error_500.status_code = 500

    good_resp = _make_mock_response("The schema has 22 tables.")
    mock_client.beta.messages.create.side_effect = [error_500, good_resp]

    sid = session_manager.create_session("acme")
    result = skill_runner.run_chat_turn(sid, "How many tables?")

    assert "22" in result["response"]
    assert mock_client.beta.messages.create.call_count == 2
    mock_time.sleep.assert_called_once_with(1)


@patch("backend.services.skill_runner.time")
@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
def test_api_500_retry_exhausted(mock_resolve, mock_get_client, mock_time):
    """API 500 on all 3 attempts raises."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    error_500 = anthropic.APIError(
        message="Internal Server Error",
        request=MagicMock(),
        body=None,
    )
    error_500.status_code = 500
    mock_client.beta.messages.create.side_effect = [error_500, error_500, error_500]

    sid = session_manager.create_session("acme")
    with pytest.raises(anthropic.APIError):
        skill_runner.run_chat_turn(sid, "How many tables?")

    assert mock_client.beta.messages.create.call_count == 3


@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.resolve_file_id", return_value="file_test")
def test_non_500_error_not_retried(mock_resolve, mock_get_client):
    """Non-500 API errors are raised immediately without retry."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    error_400 = anthropic.APIError(
        message="Bad Request",
        request=MagicMock(),
        body=None,
    )
    error_400.status_code = 400
    mock_client.beta.messages.create.side_effect = error_400

    sid = session_manager.create_session("acme")
    with pytest.raises(anthropic.APIError):
        skill_runner.run_chat_turn(sid, "How many tables?")

    assert mock_client.beta.messages.create.call_count == 1


# --- Expanded confirmation phrases ---

@pytest.mark.parametrize("phrase,expected", [
    ("yes", True),
    ("yep", True),
    ("yup", True),
    ("yeah", True),
    ("go ahead", True),
    ("fire away", True),
    ("sounds good", True),
    ("looks good to me", True),
    ("ok run it", True),
    ("lets run it", True),
    ("ok lets run it", True),
    ("correct", True),
    ("thats right", True),
    ("exactly", True),
    ("yes please", True),
    # Apostrophe variants (Option A normalization strips them)
    ("that's right", True),
    ("let's run it", True),
    ("ok let's run it", True),
    # Punctuation variants
    ("Yes!", True),
    ("Go ahead.", True),
    ("Sure!!", True),
    # Non-confirmations
    ("show me studies", False),
    ("what tables exist", False),
    ("break by race", False),
])
def test_is_confirmation_expanded(phrase, expected):
    """Expanded confirmation phrases with Option A normalization."""
    assert skill_runner._is_confirmation(phrase) == expected


# --- last_sql cleared after execution ---

@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.db_executor")
def test_last_sql_cleared_after_execution(mock_db, mock_get_client):
    """last_sql is cleared after execute_pending_sql so casual 'ok' doesn't re-execute."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    # Haiku summarization stub
    mock_summary_resp = MagicMock()
    mock_summary_resp.content = [MagicMock(text="3 studies found.")]
    mock_client.messages.create.return_value = mock_summary_resp

    mock_db.execute_query.return_value = ([{"study_id": "S1"}], False)

    sid = session_manager.create_session("acme")
    session = session_manager.get_session(sid)
    session.last_sql = "SELECT study_id FROM rpt_study WHERE access_type = 'blind'"

    result = skill_runner.execute_pending_sql(sid)
    assert result["executed_results"] is not None
    assert session.last_sql is None


# --- Composite confirmation phrases ---

@pytest.mark.parametrize("phrase,expected", [
    ("thats right run it", True),
    ("ok go ahead and run", True),
    ("yes please run it", True),
    ("sure lets do it", True),
    ("yes but change the filter", False),  # modification word "but" detected
    ("thats right, run it", True),  # punctuation stripped, composite match
    ("no thanks", False),
    ("what about the filter", False),
    ("show me more", False),
])
def test_is_confirmation_composite(phrase, expected):
    """Composite phrases like 'thats right run it' match via startswith."""
    assert skill_runner._is_confirmation(phrase) == expected


# --- _has_pending_multistep ---

def test_has_pending_multistep_true():
    """Detects multi-step plan in recent assistant history."""
    sid = session_manager.create_session("acme")
    session = session_manager.get_session(sid)
    session.history = [
        {"role": "user", "content": "show me avg heart rate per subject"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "Step 1 — I'll check how dates are stored. Shall I go ahead?"}
        ]},
    ]
    assert skill_runner._has_pending_multistep(session) is True


def test_has_pending_multistep_false():
    """Normal history without step references returns False."""
    sid = session_manager.create_session("acme")
    session = session_manager.get_session(sid)
    session.history = [
        {"role": "user", "content": "list all studies"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "I'll pull up the full list of studies. Shall I go ahead?"}
        ]},
    ]
    assert skill_runner._has_pending_multistep(session) is False


# --- execute_pending_sql with persona and followup fields ---

@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.db_executor")
def test_execute_pending_sql_returns_followup_keys(mock_db, mock_get_client):
    """execute_pending_sql result dict contains followup keys."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    mock_summary_resp = MagicMock()
    mock_summary_resp.content = [MagicMock(text="3 studies found.")]
    mock_client.messages.create.return_value = mock_summary_resp

    mock_db.execute_query.return_value = ([{"study_id": "S1"}], False)

    sid = session_manager.create_session("acme")
    session = session_manager.get_session(sid)
    session.last_sql = "SELECT study_id FROM rpt_study WHERE access_type = 'blind'"

    result = skill_runner.execute_pending_sql(sid, persona=Persona.NON_TECHNICAL)
    assert "followup_response" in result
    assert "followup_sql" in result
    assert "followup_awaiting_confirmation" in result
    assert result["followup_response"] is None  # no multistep in history


# --- SQL execution error recovery ---

@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.db_executor")
def test_execute_pending_sql_recovery_on_error(mock_db, mock_get_client):
    """On execution error, Sonnet auto-recovery returns corrected SQL for re-confirmation."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    # DB raises an error
    mock_db.execute_query.side_effect = Exception('column "mhenrtpt" does not exist')

    # Recovery call returns corrected SQL
    corrected_text = 'I\'ll correct that.\n<sql>SELECT mhterm FROM RPT_MH WHERE access_type = \'blind\'</sql>'
    mock_recovery_resp = _make_mock_response(corrected_text, "ctr_123")
    mock_client.beta.messages.create.return_value = mock_recovery_resp

    sid = session_manager.create_session("acme")
    session = session_manager.get_session(sid)
    session.container_id = "ctr_123"
    session.last_sql = "SELECT mhenrtpt FROM RPT_MH WHERE access_type = 'blind'"

    result = skill_runner.execute_pending_sql(sid)
    assert result["awaiting_confirmation"] is True
    assert result["sql"] is not None
    assert "mhterm" in result["sql"]
    # last_sql should be updated to the corrected SQL
    assert session.last_sql == result["sql"]


@patch.object(skill_runner, "_get_client")
@patch("backend.services.skill_runner.db_executor")
def test_execute_pending_sql_friendly_fallback(mock_db, mock_get_client):
    """When both execution and recovery fail, return friendly message (no raw error)."""
    mock_client = MagicMock()
    mock_get_client.return_value = mock_client

    # DB raises an error
    mock_db.execute_query.side_effect = Exception('column "mhenrtpt" does not exist')

    # Recovery also fails (API error)
    mock_client.beta.messages.create.side_effect = Exception("API timeout")

    sid = session_manager.create_session("acme")
    session = session_manager.get_session(sid)
    session.container_id = "ctr_123"
    session.last_sql = "SELECT mhenrtpt FROM RPT_MH WHERE access_type = 'blind'"

    result = skill_runner.execute_pending_sql(sid)
    # Should get friendly message, not raw Postgres error
    assert "didn't work as expected" in result["response"]
    assert "mhenrtpt" not in result["response"]
    assert result["executed_results"] is None


# ── Execution Policy Tests ──

class TestBuildResultProfile:
    def test_kpi_single_row(self):
        profile = skill_runner.build_result_profile(
            ["total_count"], [{"total_count": 42}], 1,
        )
        assert profile.shape == "kpi"
        assert not profile.has_phi
        assert not profile.has_identifier_like_fields
        assert not profile.chartable

    def test_aggregate_table(self):
        cols = ["arm", "subject_count"]
        rows = [{"arm": "A", "subject_count": 10}, {"arm": "B", "subject_count": 15}]
        profile = skill_runner.build_result_profile(cols, rows, 2)
        assert profile.shape == "aggregate_table"
        assert profile.chartable

    def test_subject_listing_detected(self):
        cols = ["usubjid", "aeterm", "aesev"]
        rows = [{"usubjid": "001", "aeterm": "headache", "aesev": "MILD"}]
        profile = skill_runner.build_result_profile(cols, rows, 1)
        assert profile.has_identifier_like_fields
        assert profile.shape == "subject_listing"

    def test_phi_detected(self):
        cols = ["USUBJID", "BRTHDTC"]
        profile = skill_runner.build_result_profile(cols, [], 0)
        assert profile.has_phi

    def test_large_result_is_listing(self):
        cols = ["visit", "value"]
        rows = [{"visit": f"V{i}", "value": i} for i in range(60)]
        profile = skill_runner.build_result_profile(cols, rows, 60)
        assert profile.shape == "subject_listing"


class TestResolveExecutionPolicy:
    def test_auto_summary_allowed(self):
        plan = skill_runner.AgentPlan(
            requested_mode="auto_summary",
            next_actions=["Show subject-level details"],
        )
        profile = skill_runner.ResultProfile(
            row_count=5, has_phi=False,
            has_identifier_like_fields=False, shape="aggregate_table",
        )
        contract = skill_runner.resolve_execution_policy(plan, profile)
        assert contract.execution_mode == "auto_summary"
        assert contract.sensitivity == "safe"
        assert contract.transparency_copy is not None

    def test_auto_summary_denied_phi(self):
        plan = skill_runner.AgentPlan(requested_mode="auto_summary")
        profile = skill_runner.ResultProfile(
            row_count=5, has_phi=True,
            has_identifier_like_fields=False, shape="aggregate_table",
        )
        contract = skill_runner.resolve_execution_policy(plan, profile)
        assert contract.execution_mode == "confirmed_detail"
        assert contract.sensitivity == "review_required"

    def test_auto_summary_denied_identifiers(self):
        plan = skill_runner.AgentPlan(requested_mode="auto_summary")
        profile = skill_runner.ResultProfile(
            row_count=10, has_phi=False,
            has_identifier_like_fields=True, shape="subject_listing",
        )
        contract = skill_runner.resolve_execution_policy(plan, profile)
        assert contract.execution_mode == "confirmed_detail"

    def test_auto_summary_denied_too_many_rows(self):
        plan = skill_runner.AgentPlan(requested_mode="auto_summary")
        profile = skill_runner.ResultProfile(
            row_count=100, has_phi=False,
            has_identifier_like_fields=False, shape="aggregate_table",
        )
        contract = skill_runner.resolve_execution_policy(plan, profile)
        assert contract.execution_mode == "confirmed_detail"

    def test_confirmed_detail_passthrough(self):
        plan = skill_runner.AgentPlan(requested_mode="confirmed_detail")
        profile = skill_runner.ResultProfile(row_count=3, shape="kpi")
        contract = skill_runner.resolve_execution_policy(plan, profile)
        assert contract.execution_mode == "confirmed_detail"

    def test_unknown_actions_filtered(self):
        plan = skill_runner.AgentPlan(
            requested_mode="auto_summary",
            next_actions=["Show subject-level details", "Do something custom", "Break down by visit"],
        )
        profile = skill_runner.ResultProfile(
            row_count=3, has_phi=False,
            has_identifier_like_fields=False, shape="kpi",
        )
        contract = skill_runner.resolve_execution_policy(plan, profile)
        assert contract.next_actions == ["Show subject-level details", "Break down by visit"]
        assert "Do something custom" not in contract.next_actions
