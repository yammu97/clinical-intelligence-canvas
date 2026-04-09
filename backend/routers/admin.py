"""
Admin router: schema upload and registry management.
"""

import logging
from typing import Optional

from fastapi import APIRouter, File, Form, UploadFile, HTTPException

from backend.models.schemas import UploadResponse, RegistryResponse
from backend.services.files_api import validate_yaml_before_upload, upload_schema
from backend.services.file_registry import register_file, get_registry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/upload", response_model=UploadResponse)
async def upload_file(
    account_id: str = Form(...),
    study_id: Optional[str] = Form(None),
    file: UploadFile = File(...),
) -> UploadResponse:
    """Upload a YAML schema file for an account/study.

    Validates YAML, uploads to Anthropic Files API, registers in local registry.

    Args:
        account_id: Account identifier.
        study_id: Optional study identifier.
        file: YAML file upload.

    Returns:
        UploadResponse with file_id, account_id, study_id, filename.
    """
    if not file.filename or not file.filename.endswith((".yaml", ".yml")):
        raise HTTPException(status_code=400, detail="Only .yaml or .yml files are accepted")

    try:
        file_bytes = await file.read()
    except Exception as e:
        logger.error("File read failed", extra={"error": str(e)})
        raise HTTPException(status_code=400, detail="Failed to read uploaded file")

    try:
        validate_yaml_before_upload(file_bytes)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    try:
        file_id = upload_schema(file_bytes, file.filename)
    except Exception as e:
        import traceback
        logger.error(
            "Files API upload failed",
            extra={"error": str(e), "traceback": traceback.format_exc()},
        )
        raise HTTPException(status_code=502, detail=f"Failed to upload to Anthropic Files API: {e}")

    register_file(account_id, file_id, file.filename, study_id=study_id)

    logger.info(
        "Schema uploaded",
        extra={"account_id": account_id, "study_id": study_id, "file_id": file_id},
    )

    return UploadResponse(
        file_id=file_id,
        account_id=account_id,
        study_id=study_id,
        filename=file.filename,
    )


@router.get("/registry", response_model=RegistryResponse)
async def get_registry_endpoint() -> RegistryResponse:
    """Return the full file registry.

    Returns:
        RegistryResponse with all accounts and their files.
    """
    registry = get_registry()
    return RegistryResponse(**registry)
