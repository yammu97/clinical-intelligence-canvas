"""Tests for session_manager service."""

import pytest
from backend.services import session_manager


@pytest.fixture(autouse=True)
def reset_sessions():
    """Reset sessions between tests."""
    session_manager._sessions.clear()
    yield
    session_manager._sessions.clear()


def test_create_session():
    """Create session returns a valid session_id."""
    sid = session_manager.create_session("acme")
    assert sid
    session = session_manager.get_session(sid)
    assert session is not None
    assert session.account_id == "acme"
    assert session.container_id is None
    assert session.turn_count == 0


def test_create_session_with_study():
    """Create session with study_id."""
    sid = session_manager.create_session("acme", study_id="S1")
    session = session_manager.get_session(sid)
    assert session.study_id == "S1"


def test_get_session_unknown():
    """Unknown session returns None."""
    assert session_manager.get_session("nonexistent") is None


def test_append_turn():
    """Append turn increases turn count and adds to history."""
    sid = session_manager.create_session("acme")
    session_manager.append_turn(sid, "hello", "world", [{"type": "text", "text": "world"}])

    session = session_manager.get_session(sid)
    assert session.turn_count == 1
    assert len(session.history) == 2  # user + assistant


def test_append_turn_with_sql():
    """Append turn with SQL saves last_sql."""
    sid = session_manager.create_session("acme")
    session_manager.append_turn(
        sid, "query", "result", [{"type": "text", "text": "result"}],
        sql="SELECT * FROM rpt_ae",
    )

    session = session_manager.get_session(sid)
    assert session.last_sql == "SELECT * FROM rpt_ae"


def test_set_container_id():
    """set_container_id updates the session."""
    sid = session_manager.create_session("acme")
    session_manager.set_container_id(sid, "cntr_123")

    session = session_manager.get_session(sid)
    assert session.container_id == "cntr_123"


def test_trim_history(monkeypatch):
    """History is trimmed when turn_count exceeds max."""
    monkeypatch.setattr(session_manager, "MAX_HISTORY_TURNS", 2)
    sid = session_manager.create_session("acme")

    for i in range(5):
        session_manager.append_turn(
            sid, f"msg{i}", f"resp{i}", [{"type": "text", "text": f"resp{i}"}],
        )

    session_manager.trim_history(sid)
    session = session_manager.get_session(sid)
    # Should keep last 6 items (3 pairs)
    assert len(session.history) == 6


def test_clear_session():
    """clear_session removes the session."""
    sid = session_manager.create_session("acme")
    session_manager.clear_session(sid)
    assert session_manager.get_session(sid) is None
