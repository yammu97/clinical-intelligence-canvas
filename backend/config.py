"""
Centralized configuration loaded from environment variables.

All credentials, paths, and constants are defined here.
No hardcoded values anywhere else in the codebase.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env from project root
_project_root = Path(__file__).resolve().parent.parent
load_dotenv(_project_root / ".env")

# ── Anthropic API ──
ANTHROPIC_API_KEY: str = os.environ.get("ANTHROPIC_API_KEY", "")
MODEL_NAME: str = os.environ.get("MODEL_NAME", "claude-opus-4-6")
MODEL_HAIKU: str = "claude-haiku-4-5-20251001"
MODEL_SONNET: str = "claude-sonnet-4-6"
SKILL_ID_KNOWLEDGE: str = os.environ.get("SKILL_ID_KNOWLEDGE", "")
SKILL_ID_SQL: str = os.environ.get("SKILL_ID_SQL", "")

# ── Beta headers ──
BETA_CODE_EXECUTION: str = "code-execution-2025-08-25"
BETA_SKILLS: str = "skills-2025-10-02"
BETA_FILES: str = "files-api-2025-04-14"
BETA_PROMPT_CACHING: str = "prompt-caching-2024-07-31"
BETAS_ALL: list[str] = [BETA_CODE_EXECUTION, BETA_SKILLS, BETA_FILES, BETA_PROMPT_CACHING]
BETAS_SKILLS: list[str] = [BETA_CODE_EXECUTION, BETA_SKILLS]
BETAS_FILES: list[str] = [BETA_FILES]

# ── Postgres ──
POSTGRES_HOST: str = os.environ.get("POSTGRES_HOST", "localhost")
POSTGRES_PORT: int = int(os.environ.get("POSTGRES_PORT", "5432"))
POSTGRES_DB: str = os.environ.get("POSTGRES_DB", "")
POSTGRES_USER: str = os.environ.get("POSTGRES_USER", "")
POSTGRES_PASSWORD: str = os.environ.get("POSTGRES_PASSWORD", "")
POSTGRES_SSLMODE: str = os.environ.get("POSTGRES_SSLMODE", "require")
POSTGRES_SSLROOTCERT: str = os.environ.get(
    "POSTGRES_SSLROOTCERT",
    str(Path(__file__).resolve().parent / "data" / "rds-combined-ca-bundle.pem"),
)
DB_QUERY_TIMEOUT_SECONDS: int = 30
DB_MAX_ROWS: int = 1000

# ── File Registry ──
REGISTRY_FILE_PATH: str = os.environ.get(
    "REGISTRY_FILE_PATH",
    str(_project_root / "backend" / "data" / "registry.json"),
)

# ── Session ──
MAX_HISTORY_TURNS: int = int(os.environ.get("MAX_HISTORY_TURNS", "10"))
MAX_PAUSE_TURN_RETRIES: int = 5

# ── Guardrail ──
PHI_COLUMNS: list[str] = ["USUBJID", "BRTHDTC", "SEX", "BIRTHDT", "AGE"]

# ── Logging ──
LOG_LEVEL: str = os.environ.get("LOG_LEVEL", "INFO")
LOG_FORMAT: str = "json"
