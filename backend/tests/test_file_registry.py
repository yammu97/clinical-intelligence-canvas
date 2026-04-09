"""Tests for file_registry service."""

import json
import os
import tempfile
import pytest

from backend.services import file_registry


@pytest.fixture(autouse=True)
def tmp_registry(monkeypatch, tmp_path):
    """Use a temp file for registry during tests."""
    registry_path = str(tmp_path / "registry.json")
    monkeypatch.setattr(file_registry, "REGISTRY_FILE_PATH", registry_path)
    return registry_path


def test_register_account_file(tmp_registry):
    """Register a file at account level and verify."""
    file_registry.register_file("acme", "file_001", "schema.yaml")

    reg = file_registry.get_registry()
    assert "acme" in reg["accounts"]
    assert reg["accounts"]["acme"]["file_id"] == "file_001"
    assert reg["accounts"]["acme"]["filename"] == "schema.yaml"
    assert reg["accounts"]["acme"]["uploaded_at"]  # non-empty


def test_register_study_file(tmp_registry):
    """Register a file at study level under an account."""
    file_registry.register_file("acme", "file_001", "schema.yaml")
    file_registry.register_file("acme", "file_002", "study_schema.yaml", study_id="STUDY_001")

    reg = file_registry.get_registry()
    study = reg["accounts"]["acme"]["studies"]["STUDY_001"]
    assert study["file_id"] == "file_002"
    assert study["filename"] == "study_schema.yaml"


def test_resolve_file_id_account_level(tmp_registry):
    """Resolve returns account-level file_id."""
    file_registry.register_file("acme", "file_001", "schema.yaml")

    assert file_registry.resolve_file_id("acme") == "file_001"


def test_resolve_file_id_study_fallback(tmp_registry):
    """Resolve falls back to account-level when study has no file."""
    file_registry.register_file("acme", "file_001", "schema.yaml")

    # Study not registered — should fallback to account level
    assert file_registry.resolve_file_id("acme", study_id="UNKNOWN") == "file_001"


def test_resolve_file_id_study_override(tmp_registry):
    """Study-level file_id takes priority over account-level."""
    file_registry.register_file("acme", "file_001", "schema.yaml")
    file_registry.register_file("acme", "file_002", "study.yaml", study_id="S1")

    assert file_registry.resolve_file_id("acme", study_id="S1") == "file_002"


def test_resolve_file_id_unknown_account(tmp_registry):
    """Unknown account returns None."""
    assert file_registry.resolve_file_id("unknown") is None


def test_atomic_write_persists(tmp_registry):
    """Verify the file on disk matches the in-memory registry."""
    file_registry.register_file("acme", "file_001", "schema.yaml")

    with open(tmp_registry, "r") as f:
        on_disk = json.load(f)

    assert on_disk["accounts"]["acme"]["file_id"] == "file_001"


def test_empty_registry_returns_structure(tmp_registry):
    """Empty registry returns proper structure."""
    reg = file_registry.get_registry()
    assert reg == {"accounts": {}}
