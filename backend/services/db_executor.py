"""
Read-only Postgres query executor with connection pooling.

Uses ThreadedConnectionPool for safe concurrent access.
Enforces read-only at connection level, with query timeout and row limit.
"""

import logging
from typing import Optional

import psycopg2
import psycopg2.extras
import psycopg2.pool

from backend.config import (
    POSTGRES_HOST,
    POSTGRES_PORT,
    POSTGRES_DB,
    POSTGRES_USER,
    POSTGRES_PASSWORD,
    POSTGRES_SSLMODE,
    POSTGRES_SSLROOTCERT,
    DB_QUERY_TIMEOUT_SECONDS,
    DB_MAX_ROWS,
)

logger = logging.getLogger(__name__)

_pool: Optional[psycopg2.pool.ThreadedConnectionPool] = None

_CONNECT_KWARGS = dict(
    host=POSTGRES_HOST,
    port=POSTGRES_PORT,
    dbname=POSTGRES_DB,
    user=POSTGRES_USER,
    password=POSTGRES_PASSWORD,
    sslmode=POSTGRES_SSLMODE,
    sslrootcert=POSTGRES_SSLROOTCERT,
    options=f"-c statement_timeout={DB_QUERY_TIMEOUT_SECONDS * 1000} -c search_path=cqs,public",
)


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Lazy-init the connection pool (min=1, max=10)."""
    global _pool
    if _pool is None or _pool.closed:
        _pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=1, maxconn=10, **_CONNECT_KWARGS,
        )
        logger.info("Connection pool created", extra={"host": POSTGRES_HOST, "db": POSTGRES_DB})
    return _pool


def connect() -> psycopg2.extensions.connection:
    """Get a connection from the pool. Caller must call putconn() when done.

    Each connection is set to read-only + autocommit.
    """
    pool = _get_pool()
    conn = pool.getconn()
    try:
        conn.set_session(readonly=True, autocommit=True)
    except psycopg2.OperationalError:
        pool.putconn(conn, close=True)
        raise
    return conn


def _putconn(conn: psycopg2.extensions.connection, broken: bool = False) -> None:
    """Return a connection to the pool. Mark broken if OperationalError occurred."""
    pool = _get_pool()
    if broken:
        pool.putconn(conn, close=True)
    else:
        pool.putconn(conn)


def _format_rows(rows: list) -> tuple[list[dict], bool]:
    """Cap rows at DB_MAX_ROWS and return (results, truncated)."""
    truncated = len(rows) > DB_MAX_ROWS
    if truncated:
        rows = rows[:DB_MAX_ROWS]
    logger.info("Query executed", extra={"row_count": len(rows), "truncated": truncated})
    return [dict(row) for row in rows], truncated


def execute_query(sql: str, study_id: str = "") -> tuple[list[dict], bool]:
    """Execute a read-only SQL query and return results.

    Args:
        sql: Validated SELECT query string.
        study_id: Session study_id for cross-study access enforcement.

    Returns:
        Tuple of (results as list of dicts, truncated flag).
        Results are capped at DB_MAX_ROWS.

    Raises:
        psycopg2.Error: On database errors.
    """
    from backend.services.guardrail import inject_access_filter, inject_study_filter
    sql = inject_access_filter(sql)
    if study_id:
        sql = inject_study_filter(sql, study_id)

    conn = connect()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql)
            rows = cur.fetchmany(DB_MAX_ROWS + 1)
    except psycopg2.OperationalError:
        # Connection broken — close it and retry with fresh one
        _putconn(conn, broken=True)
        conn = connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql)
                rows = cur.fetchmany(DB_MAX_ROWS + 1)
        except Exception:
            _putconn(conn)
            raise
        _putconn(conn)
        return _format_rows(rows)
    except Exception:
        # SQL error (syntax, bad column, etc.) — return conn, re-raise
        _putconn(conn)
        raise
    _putconn(conn)
    return _format_rows(rows)


def explain_query(sql: str) -> Optional[str]:
    """Dry-run SQL via EXPLAIN to catch syntax/schema errors.

    Returns None on success, or the Postgres error message on failure.
    Does NOT execute the query or return any data.
    """
    from backend.services.guardrail import inject_access_filter
    sql = inject_access_filter(sql)

    conn = connect()
    broken = False
    try:
        with conn.cursor() as cur:
            cur.execute(f"EXPLAIN (FORMAT JSON) {sql}")
        return None
    except psycopg2.OperationalError as e:
        broken = True
        logger.warning("EXPLAIN_CONN_BROKEN", extra={"error": str(e)})
        return str(e)
    except psycopg2.Error as e:
        return e.pgerror or str(e)
    finally:
        _putconn(conn, broken=broken)


def close() -> None:
    """Close all connections in the pool."""
    global _pool
    if _pool is not None and not _pool.closed:
        _pool.closeall()
        _pool = None
        logger.info("Connection pool closed")
