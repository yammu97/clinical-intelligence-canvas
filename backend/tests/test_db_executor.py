"""Tests for db_executor service."""

import pytest
from unittest.mock import MagicMock, patch

from backend.services import db_executor


@pytest.fixture(autouse=True)
def reset_conn():
    """Reset the module-level connection between tests."""
    db_executor._conn = None
    yield
    db_executor._conn = None


@patch("backend.services.db_executor.psycopg2.connect")
def test_connect_creates_readonly_connection(mock_connect):
    """Connection should be set to read-only."""
    mock_conn = MagicMock()
    mock_connect.return_value = mock_conn

    conn = db_executor.connect()

    mock_conn.set_session.assert_called_once_with(readonly=True, autocommit=True)
    assert conn == mock_conn


@patch("backend.services.db_executor.psycopg2.connect")
def test_execute_query_returns_results(mock_connect):
    """Execute returns list of dicts."""
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.fetchmany.return_value = [
        {"aeterm": "Headache", "aesev": "MILD"},
        {"aeterm": "Nausea", "aesev": "MODERATE"},
    ]
    mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cursor)
    mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
    mock_connect.return_value = mock_conn

    db_executor._conn = mock_conn
    results, truncated = db_executor.execute_query("SELECT aeterm, aesev FROM rpt_ae")

    assert len(results) == 2
    assert results[0]["aeterm"] == "Headache"
    assert truncated is False


@patch("backend.services.db_executor.psycopg2.connect")
def test_execute_query_truncation(mock_connect):
    """Results exceeding DB_MAX_ROWS are truncated."""
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    # Return MAX_ROWS + 1 to trigger truncation
    mock_cursor.fetchmany.return_value = [{"id": i} for i in range(1002)]
    mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cursor)
    mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
    mock_connect.return_value = mock_conn

    db_executor._conn = mock_conn
    results, truncated = db_executor.execute_query("SELECT * FROM rpt_ae")

    assert len(results) == 1000
    assert truncated is True


@patch("backend.services.db_executor.psycopg2.connect")
def test_execute_query_db_error(mock_connect):
    """Database errors propagate as exceptions."""
    import psycopg2

    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.execute.side_effect = psycopg2.Error("connection lost")
    mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cursor)
    mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
    mock_connect.return_value = mock_conn

    db_executor._conn = mock_conn
    with pytest.raises(psycopg2.Error):
        db_executor.execute_query("SELECT * FROM rpt_ae")
