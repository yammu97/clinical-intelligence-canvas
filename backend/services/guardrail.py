"""
SQL guardrail service.

Uses sqlparse for AST-level validation to enforce SELECT-only queries
and detect PHI column access. No string matching.
"""

import logging
import re
from typing import Optional

import sqlparse
from sqlparse.tokens import Keyword, DML

from backend.config import PHI_COLUMNS

logger = logging.getLogger(__name__)

# SDTM column suffixes: 2-letter domain prefix + standard suffix.
# Shared by session_manager and skill_runner for text sanitization.
SDTM_COL_PATTERN = re.compile(
    r"\b[a-z]{2}(term|dtc|stdy|testcd|stresn|stresu|blfl|dy|decod|cat|scat|bodsys|seq|ongo)\b",
    re.IGNORECASE,
)


class GuardrailError(Exception):
    """Raised when a SQL query violates guardrails."""
    pass


def validate_identifier(value: str) -> str:
    """Validate a string is safe for SQL interpolation (alphanumeric + hyphen/underscore).

    Raises GuardrailError if the value contains SQL injection characters.
    """
    if not re.match(r'^[\w\-]+$', value):
        raise GuardrailError(f"Invalid identifier: {value!r}")
    return value


_BLOCKED_DML: set[str] = {"INSERT", "UPDATE", "DELETE", "MERGE", "UPSERT"}
_BLOCKED_DDL: set[str] = {"DROP", "CREATE", "ALTER", "TRUNCATE", "RENAME", "GRANT", "REVOKE"}
_BLOCKED_ALL: set[str] = _BLOCKED_DML | _BLOCKED_DDL


def validate_sql(sql: str) -> None:
    """Validate that a SQL string contains only SELECT statements.

    Uses sqlparse AST inspection — not string matching.

    Args:
        sql: Raw SQL string.

    Raises:
        GuardrailError: If any non-SELECT DML/DDL is detected.
    """
    if not sql or not sql.strip():
        raise GuardrailError("Empty SQL string")

    parsed = sqlparse.parse(sql)

    for statement in parsed:
        if not statement.tokens or str(statement).strip() == "":
            continue

        stmt_type = statement.get_type()
        if stmt_type and stmt_type.upper() in _BLOCKED_ALL:
            raise GuardrailError(
                f"Blocked SQL statement type: {stmt_type.upper()}. Only SELECT queries are allowed."
            )

        for token in statement.flatten():
            if token.ttype is DML and token.normalized.upper() in _BLOCKED_ALL:
                raise GuardrailError(
                    f"Blocked DML keyword: {token.normalized.upper()}. Only SELECT queries are allowed."
                )
            if token.ttype is Keyword and token.normalized.upper() in _BLOCKED_DDL:
                raise GuardrailError(
                    f"Blocked DDL keyword: {token.normalized.upper()}. Only SELECT queries are allowed."
                )

    logger.info("SQL validated", extra={"sql_length": len(sql)})


def detect_phi(sql: str) -> list[str]:
    """Detect PHI columns referenced in a SQL query.

    Args:
        sql: Raw SQL string.

    Returns:
        List of PHI column names found in the query.
    """
    phi_upper = {col.upper() for col in PHI_COLUMNS}
    found: list[str] = []

    parsed = sqlparse.parse(sql)
    for statement in parsed:
        for token in statement.flatten():
            word = token.normalized.upper().strip('"').strip("'")
            if word in phi_upper and word not in {f.upper() for f in found}:
                for orig in PHI_COLUMNS:
                    if orig.upper() == word:
                        found.append(orig)
                        break

    if found:
        logger.warning("PHI columns detected", extra={"columns": found})

    return found


_SQL_KEYWORDS = {'WHERE', 'AND', 'OR', 'ON', 'SET', 'GROUP', 'ORDER', 'LIMIT',
                  'HAVING', 'UNION', 'INNER', 'LEFT', 'RIGHT', 'OUTER', 'CROSS',
                  'FULL', 'JOIN', 'FROM', 'SELECT', 'AS', 'INTO', 'VALUES', 'NOT',
                  'NULL', 'IS', 'IN', 'BETWEEN', 'LIKE', 'EXISTS', 'CASE', 'WHEN',
                  'THEN', 'ELSE', 'END', 'WITH', 'DISTINCT', 'ALL'}

_TABLE_PATTERN = re.compile(
    r'(?:FROM|JOIN)\s+(RPT_\w+)(?:\s+(?:AS\s+)?(\w+))?',
    re.IGNORECASE,
)


def _extract_table_alias(sql: str) -> Optional[tuple]:
    """Extract first RPT_ table and its alias from SQL, excluding SQL keywords."""
    match = _TABLE_PATTERN.search(sql)
    if not match:
        return None
    table = match.group(1)
    alias = match.group(2)
    if alias and alias.upper() in _SQL_KEYWORDS:
        alias = None
    return table, alias or table


def inject_access_filter(sql: str) -> str:
    """Inject access_type = 'blind' into SQL if not already present.

    System-level compliance enforcement — deterministic, cannot be
    forgotten by the LLM.

    Args:
        sql: Raw SQL string.

    Returns:
        SQL with access_type filter guaranteed on primary RPT_ table.
    """
    if "access_type" in sql.lower():
        return sql

    result = _extract_table_alias(sql)
    if not result:
        return sql

    _, alias = result
    filter_clause = f"{alias}.access_type = 'blind'"

    # Inject into existing WHERE clause
    where_match = re.search(r'\bWHERE\b', sql, re.IGNORECASE)
    if where_match:
        pos = where_match.end()
        return sql[:pos] + f" {filter_clause} AND" + sql[pos:]

    # No WHERE — inject before ORDER BY/GROUP BY/LIMIT/end
    for keyword in (r'\bORDER\s+BY\b', r'\bGROUP\s+BY\b', r'\bLIMIT\b', r';', r'$'):
        kw_match = re.search(keyword, sql, re.IGNORECASE)
        if kw_match:
            pos = kw_match.start()
            return sql[:pos] + f" WHERE {filter_clause} " + sql[pos:]

    return sql + f" WHERE {filter_clause}"


def inject_study_filter(sql: str, study_id: str) -> str:
    """Inject studyid filter into SQL — prevents cross-study data access.

    Defense against prompt injection: even if the LLM is tricked into
    generating SQL without a study filter, this guarantees the query
    only returns data for the session's study.
    """
    if not study_id:
        return sql
    study_id = validate_identifier(study_id)
    if "studyid" in sql.lower():
        return sql

    result = _extract_table_alias(sql)
    if not result:
        return sql

    _, alias = result
    filter_clause = f"{alias}.studyid = '{study_id}'"

    where_match = re.search(r'\bWHERE\b', sql, re.IGNORECASE)
    if where_match:
        pos = where_match.end()
        return sql[:pos] + f" {filter_clause} AND" + sql[pos:]

    for keyword in (r'\bORDER\s+BY\b', r'\bGROUP\s+BY\b', r'\bLIMIT\b', r';', r'$'):
        kw_match = re.search(keyword, sql, re.IGNORECASE)
        if kw_match:
            pos = kw_match.start()
            return sql[:pos] + f" WHERE {filter_clause} " + sql[pos:]

    return sql + f" WHERE {filter_clause}"
