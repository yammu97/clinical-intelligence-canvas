"""Tests for guardrail service."""

import pytest
from backend.services.guardrail import validate_sql, detect_phi, GuardrailError


# ── validate_sql ──

class TestValidateSQL:
    def test_select_passes(self):
        """Simple SELECT should pass."""
        validate_sql("SELECT * FROM rpt_ae")

    def test_select_with_join_passes(self):
        """SELECT with JOIN should pass."""
        validate_sql(
            "SELECT a.aeterm, b.studyid "
            "FROM rpt_ae a INNER JOIN rpt_subject_disposition b "
            "ON a.comprehendid = b.comprehendid"
        )

    def test_select_with_where_passes(self):
        """SELECT with WHERE clause should pass."""
        validate_sql("SELECT aeterm FROM rpt_ae WHERE aesev = 'SEVERE'")

    def test_delete_blocked(self):
        """DELETE should be blocked."""
        with pytest.raises(GuardrailError, match="DELETE"):
            validate_sql("DELETE FROM rpt_ae")

    def test_update_blocked(self):
        """UPDATE should be blocked."""
        with pytest.raises(GuardrailError, match="UPDATE"):
            validate_sql("UPDATE rpt_ae SET aeterm = 'test'")

    def test_insert_blocked(self):
        """INSERT should be blocked."""
        with pytest.raises(GuardrailError, match="INSERT"):
            validate_sql("INSERT INTO rpt_ae (aeterm) VALUES ('test')")

    def test_drop_blocked(self):
        """DROP should be blocked."""
        with pytest.raises(GuardrailError, match="DROP"):
            validate_sql("DROP TABLE rpt_ae")

    def test_truncate_blocked(self):
        """TRUNCATE should be blocked."""
        with pytest.raises(GuardrailError, match="TRUNCATE"):
            validate_sql("TRUNCATE TABLE rpt_ae")

    def test_empty_sql_blocked(self):
        """Empty SQL should be blocked."""
        with pytest.raises(GuardrailError, match="Empty"):
            validate_sql("")

    def test_whitespace_only_blocked(self):
        """Whitespace-only SQL should be blocked."""
        with pytest.raises(GuardrailError, match="Empty"):
            validate_sql("   ")


# ── detect_phi ──

class TestDetectPHI:
    def test_no_phi(self):
        """Query without PHI columns returns empty list."""
        result = detect_phi("SELECT aeterm, aesev FROM rpt_ae")
        assert result == []

    def test_detects_usubjid(self):
        """USUBJID should be detected."""
        result = detect_phi("SELECT usubjid, aeterm FROM rpt_ae")
        assert "USUBJID" in result

    def test_detects_multiple_phi(self):
        """Multiple PHI columns should all be detected."""
        result = detect_phi("SELECT usubjid, brthdtc, sex FROM rpt_ae")
        assert set(result) == {"USUBJID", "BRTHDTC", "SEX"}

    def test_case_insensitive(self):
        """PHI detection is case-insensitive."""
        result = detect_phi("SELECT USUBJID, brthdtc FROM rpt_ae")
        assert "USUBJID" in result
        assert "BRTHDTC" in result
