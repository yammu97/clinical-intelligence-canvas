"""
Schema reader for SDTM YAML files injected into the container at runtime.

Uses $INPUT_DIR environment variable to discover the file path dynamically.
Caches the resolved path after first discovery.
"""

import os
import time
import yaml
from typing import Optional

# Module-level cache for discovered path
_cached_schema_path: Optional[str] = None

# Retry settings for file discovery (container mount timing)
_MAX_RETRIES = 3
_RETRY_DELAY_SECONDS = 2


def locate_schema_file() -> str:
    """Discover the injected YAML schema file path dynamically.

    Reads $INPUT_DIR env var and walks the directory tree to find
    the first .yaml or .yml file. Retries up to 3 times with a 2s
    delay to handle container mount timing.

    Returns:
        Absolute path to the schema YAML file.

    Raises:
        FileNotFoundError: If no YAML file is found after retries.
    """
    global _cached_schema_path
    if _cached_schema_path is not None:
        return _cached_schema_path

    input_dir = os.environ.get("INPUT_DIR", "/files/input")

    for attempt in range(_MAX_RETRIES):
        for root, _dirs, files in os.walk(input_dir):
            for f in files:
                if f.endswith((".yaml", ".yml")):
                    _cached_schema_path = os.path.join(root, f)
                    return _cached_schema_path

        if attempt < _MAX_RETRIES - 1:
            time.sleep(_RETRY_DELAY_SECONDS)

    raise FileNotFoundError(
        f"No .yaml or .yml file found under {input_dir} after {_MAX_RETRIES} attempts. "
        f"Contents: {os.listdir(input_dir) if os.path.exists(input_dir) else 'dir not found'}"
    )


def parse_schema(path: str) -> dict:
    """Parse a YAML schema file into a structured dict.

    Args:
        path: Absolute path to the YAML file.

    Returns:
        Parsed schema as a dictionary with keys: schema, tables, metadata.
    """
    with open(path, "r") as f:
        return yaml.safe_load(f)


def list_domains(schema: dict) -> list[str]:
    """Return all domain/table names from the schema.

    Args:
        schema: Parsed schema dict.

    Returns:
        List of table name strings.
    """
    tables = schema.get("tables", [])
    return [t["table"] for t in tables if "table" in t]


def get_domain(schema: dict, domain_name: str) -> Optional[dict]:
    """Return a single domain/table definition by name.

    Args:
        schema: Parsed schema dict.
        domain_name: Table name to look up (case-insensitive).

    Returns:
        Table dict with keys: table, description, columns. None if not found.
    """
    domain_upper = domain_name.upper()
    for t in schema.get("tables", []):
        if t.get("table", "").upper() == domain_upper:
            return t
    return None


def get_variable(schema: dict, domain_name: str, variable_name: str) -> Optional[dict]:
    """Return a single variable/column definition from a domain.

    Args:
        schema: Parsed schema dict.
        domain_name: Table name (case-insensitive).
        variable_name: Column name (case-insensitive).

    Returns:
        Column dict with keys: column, type, description. None if not found.
    """
    domain = get_domain(schema, domain_name)
    if domain is None:
        return None

    var_upper = variable_name.upper()
    for col in domain.get("columns", []):
        if col.get("column", "").upper() == var_upper:
            return col
    return None
