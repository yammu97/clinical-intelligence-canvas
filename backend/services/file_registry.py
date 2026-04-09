"""
JSON file-based registry for tracking uploaded schema files.

Registry maps account_id → file_id, with optional study-level overrides.
All writes are atomic (write to temp file, then rename).
"""

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from typing import Optional

from backend.config import REGISTRY_FILE_PATH

logger = logging.getLogger(__name__)


def _read_registry() -> dict:
    """Read the registry file from disk.

    Returns:
        Registry dict. Empty structure if file doesn't exist.
    """
    if not os.path.exists(REGISTRY_FILE_PATH):
        return {"accounts": {}}
    with open(REGISTRY_FILE_PATH, "r") as f:
        return json.load(f)


def _write_registry(data: dict) -> None:
    """Atomically write the registry to disk.

    Writes to a temp file in the same directory, then renames.

    Args:
        data: Registry dict to persist.
    """
    dir_path = os.path.dirname(REGISTRY_FILE_PATH)
    os.makedirs(dir_path, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(dir=dir_path, suffix=".json.tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, REGISTRY_FILE_PATH)
        logger.info("Registry written", extra={"path": REGISTRY_FILE_PATH})
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def register_file(
    account_id: str,
    file_id: str,
    filename: str,
    study_id: Optional[str] = None,
) -> None:
    """Register an uploaded file in the registry.

    Args:
        account_id: Account identifier.
        file_id: Anthropic Files API file ID.
        filename: Original filename.
        study_id: Optional study identifier for study-level override.
    """
    registry = _read_registry()
    accounts = registry.setdefault("accounts", {})
    now = datetime.now(timezone.utc).isoformat()

    if study_id:
        account = accounts.setdefault(account_id, {
            "file_id": "",
            "filename": "",
            "uploaded_at": "",
            "studies": {},
        })
        account.setdefault("studies", {})[study_id] = {
            "file_id": file_id,
            "filename": filename,
            "uploaded_at": now,
        }
        logger.info(
            "Registered study file",
            extra={"account_id": account_id, "study_id": study_id, "file_id": file_id},
        )
    else:
        account = accounts.setdefault(account_id, {"studies": {}})
        account["file_id"] = file_id
        account["filename"] = filename
        account["uploaded_at"] = now
        logger.info(
            "Registered account file",
            extra={"account_id": account_id, "file_id": file_id},
        )

    _write_registry(registry)


def resolve_file_id(account_id: str, study_id: Optional[str] = None) -> Optional[str]:
    """Resolve the file_id for a given account/study.

    Fallback logic: study-level file → account-level file → None.

    Args:
        account_id: Account identifier.
        study_id: Optional study identifier.

    Returns:
        file_id if found, None otherwise.
    """
    registry = _read_registry()
    account = registry.get("accounts", {}).get(account_id)
    if account is None:
        return None

    # Try study-level first
    if study_id:
        study = account.get("studies", {}).get(study_id)
        if study and study.get("file_id"):
            return study["file_id"]

    # Fallback to account-level
    return account.get("file_id") or None


def get_registry() -> dict:
    """Return the full registry contents.

    Returns:
        Complete registry dict.
    """
    return _read_registry()
