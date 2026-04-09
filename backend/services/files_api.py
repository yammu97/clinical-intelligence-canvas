"""
Wrapper around Anthropic Files API for schema upload and retrieval.

Includes YAML validation before upload and retry logic with exponential backoff.
"""

import logging
import time
from typing import Optional

import yaml
import anthropic

from backend.config import ANTHROPIC_API_KEY, BETAS_FILES

logger = logging.getLogger(__name__)

_client: Optional[anthropic.Anthropic] = None


def _get_client() -> anthropic.Anthropic:
    """Get or create the Anthropic client singleton.

    Returns:
        Anthropic client instance.
    """
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    return _client


def validate_yaml_before_upload(file_bytes: bytes) -> dict:
    """Validate that file bytes are parseable as YAML.

    Args:
        file_bytes: Raw file content.

    Returns:
        Parsed YAML as dict.

    Raises:
        ValueError: If the content is not valid YAML.
    """
    try:
        parsed = yaml.safe_load(file_bytes)
    except yaml.YAMLError as e:
        raise ValueError(f"Invalid YAML content: {e}") from e

    if not isinstance(parsed, dict):
        raise ValueError("YAML must parse to a dictionary at the top level")

    if "tables" not in parsed:
        raise ValueError("YAML schema must contain a 'tables' key")

    return parsed


def upload_schema(file_bytes: bytes, filename: str, max_retries: int = 3) -> str:
    """Upload a schema file to the Anthropic Files API.

    Retries with exponential backoff on transient failures.

    Args:
        file_bytes: Raw file content.
        filename: Original filename.
        max_retries: Maximum retry attempts.

    Returns:
        file_id from the Files API.

    Raises:
        anthropic.APIError: If all retries fail.
    """
    client = _get_client()

    for attempt in range(max_retries):
        try:
            file_obj = client.beta.files.upload(
                file=(filename, file_bytes),
                betas=BETAS_FILES,
            )
            logger.info(
                "File uploaded",
                extra={"file_id": file_obj.id, "uploaded_filename": filename, "size": len(file_bytes)},
            )
            return file_obj.id
        except anthropic.APIError as e:
            if attempt < max_retries - 1:
                wait = 2 ** attempt
                logger.warning(
                    "Upload retry",
                    extra={"attempt": attempt + 1, "wait_seconds": wait, "error": str(e)},
                )
                time.sleep(wait)
            else:
                logger.error("Upload failed after retries", extra={"error": str(e)})
                raise
