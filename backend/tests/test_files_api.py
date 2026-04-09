"""Tests for files_api service."""

import pytest
from unittest.mock import MagicMock, patch

from backend.services import files_api


@pytest.fixture(autouse=True)
def reset_client():
    """Reset the module-level client singleton between tests."""
    files_api._client = None
    yield
    files_api._client = None


def test_validate_yaml_valid():
    """Valid YAML with tables key passes validation."""
    content = b"tables:\n  - table: RPT_AE\n    columns: []\n"
    result = files_api.validate_yaml_before_upload(content)
    assert "tables" in result


def test_validate_yaml_invalid_syntax():
    """Invalid YAML raises ValueError."""
    with pytest.raises(ValueError, match="Invalid YAML"):
        files_api.validate_yaml_before_upload(b"key: [unclosed bracket")


def test_validate_yaml_missing_tables():
    """YAML without tables key raises ValueError."""
    with pytest.raises(ValueError, match="tables"):
        files_api.validate_yaml_before_upload(b"schema:\n  name: test\n")


def test_validate_yaml_not_dict():
    """YAML that parses to non-dict raises ValueError."""
    with pytest.raises(ValueError, match="dictionary"):
        files_api.validate_yaml_before_upload(b"- item1\n- item2\n")


@patch.object(files_api, "_get_client")
def test_upload_schema_success(mock_get_client):
    """Successful upload returns file_id."""
    mock_client = MagicMock()
    mock_file = MagicMock()
    mock_file.id = "file_test123"
    mock_client.beta.files.upload.return_value = mock_file
    mock_get_client.return_value = mock_client

    result = files_api.upload_schema(b"content", "schema.yaml")
    assert result == "file_test123"


@patch.object(files_api, "_get_client")
def test_upload_schema_retry_on_failure(mock_get_client):
    """Upload retries on transient API error then succeeds."""
    import anthropic

    mock_client = MagicMock()
    mock_file = MagicMock()
    mock_file.id = "file_retry_ok"

    # Fail first, succeed second
    mock_client.beta.files.upload.side_effect = [
        anthropic.APIError(
            message="transient",
            request=MagicMock(),
            body=None,
        ),
        mock_file,
    ]
    mock_get_client.return_value = mock_client

    with patch("backend.services.files_api.time.sleep"):
        result = files_api.upload_schema(b"content", "schema.yaml", max_retries=2)

    assert result == "file_retry_ok"
    assert mock_client.beta.files.upload.call_count == 2
