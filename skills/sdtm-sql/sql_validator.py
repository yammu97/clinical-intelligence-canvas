"""
SQL validator for SDTM queries.

Uses sqlparse for AST-level checking to enforce SELECT-only queries
and detect PHI column access.
"""

import sqlparse
from sqlparse.sql import Statement
from sqlparse.tokens import Keyword, DML


class GuardrailError(Exception):
    """Raised when a SQL query violates guardrails."""
    pass


# Blocked statement types at the AST level
_BLOCKED_DML = {"INSERT", "UPDATE", "DELETE", "MERGE", "UPSERT"}
_BLOCKED_DDL = {"DROP", "CREATE", "ALTER", "TRUNCATE", "RENAME", "GRANT", "REVOKE"}
_BLOCKED_ALL = _BLOCKED_DML | _BLOCKED_DDL


def validate_sql(sql_string: str) -> None:
    """Validate that a SQL string contains only SELECT statements.

    Uses sqlparse to parse the AST and inspect statement types.
    Raises GuardrailError if any non-SELECT DML/DDL is detected.

    Args:
        sql_string: Raw SQL string to validate.

    Raises:
        GuardrailError: If the SQL contains blocked statement types.
    """
    if not sql_string or not sql_string.strip():
        raise GuardrailError("Empty SQL string")

    parsed = sqlparse.parse(sql_string)

    for statement in parsed:
        # Skip empty statements (trailing semicolons)
        if not statement.tokens or str(statement).strip() == "":
            continue

        stmt_type = statement.get_type()

        # sqlparse returns the statement type as a string
        if stmt_type and stmt_type.upper() in _BLOCKED_ALL:
            raise GuardrailError(
                f"Blocked SQL statement type: {stmt_type.upper()}. "
                f"Only SELECT queries are allowed."
            )

        # Additional token-level scan for edge cases sqlparse might miss
        for token in statement.flatten():
            if token.ttype is DML and token.normalized.upper() in _BLOCKED_ALL:
                raise GuardrailError(
                    f"Blocked DML keyword detected: {token.normalized.upper()}. "
                    f"Only SELECT queries are allowed."
                )
            if token.ttype is Keyword and token.normalized.upper() in {"TRUNCATE", "DROP", "ALTER", "GRANT", "REVOKE"}:
                raise GuardrailError(
                    f"Blocked DDL keyword detected: {token.normalized.upper()}. "
                    f"Only SELECT queries are allowed."
                )


def detect_phi_columns(sql_string: str, phi_list: list[str]) -> list[str]:
    """Detect PHI columns referenced in a SQL query.

    Performs case-insensitive matching of column names against the PHI list
    using the parsed token stream.

    Args:
        sql_string: Raw SQL string to check.
        phi_list: List of PHI column names (case-insensitive).

    Returns:
        List of PHI column names found in the query.
    """
    phi_upper = {col.upper() for col in phi_list}
    found = []

    parsed = sqlparse.parse(sql_string)
    for statement in parsed:
        for token in statement.flatten():
            word = token.normalized.upper().strip('"').strip("'")
            if word in phi_upper and word not in [f.upper() for f in found]:
                # Return in original casing from phi_list
                for orig in phi_list:
                    if orig.upper() == word:
                        found.append(orig)
                        break

    return found
