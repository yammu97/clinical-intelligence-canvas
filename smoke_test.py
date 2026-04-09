"""
Backend smoke test: exercises all 4 endpoints in sequence.

1. POST /admin/upload → upload the validated YAML
2. GET /admin/registry → confirm entry appears
3. POST /chat/session/new → get session_id
4. POST /chat/message → ask a schema question, confirm real domain names
"""

import json
import sys
import requests

BASE_URL = "http://localhost:8000"
SCHEMA_PATH = "clinical_trial_sdtm_schema.yaml"
ACCOUNT_ID = "demo_account"


def test_upload():
    """POST /admin/upload with the SDTM YAML file."""
    print("\n[1/4] POST /admin/upload")
    with open(SCHEMA_PATH, "rb") as f:
        resp = requests.post(
            f"{BASE_URL}/admin/upload",
            data={"account_id": ACCOUNT_ID},
            files={"file": ("clinical_trial_sdtm_schema.yaml", f, "application/x-yaml")},
        )
    assert resp.status_code == 200, f"Upload failed: {resp.status_code} {resp.text}"
    data = resp.json()
    assert data["file_id"], "No file_id in response"
    assert data["account_id"] == ACCOUNT_ID
    print(f"  [PASS] file_id={data['file_id']}")
    return data


def test_registry():
    """GET /admin/registry → confirm account entry exists."""
    print("\n[2/4] GET /admin/registry")
    resp = requests.get(f"{BASE_URL}/admin/registry")
    assert resp.status_code == 200, f"Registry failed: {resp.status_code}"
    data = resp.json()
    assert ACCOUNT_ID in data["accounts"], f"Account {ACCOUNT_ID} not in registry"
    entry = data["accounts"][ACCOUNT_ID]
    assert entry["file_id"], "No file_id in registry entry"
    print(f"  [PASS] Found account in registry: file_id={entry['file_id']}")
    return data


def test_new_session():
    """POST /chat/session/new → get session_id."""
    print("\n[3/4] POST /chat/session/new")
    resp = requests.post(
        f"{BASE_URL}/chat/session/new",
        json={"account_id": ACCOUNT_ID},
    )
    assert resp.status_code == 200, f"Session creation failed: {resp.status_code} {resp.text}"
    data = resp.json()
    assert data["session_id"], "No session_id in response"
    print(f"  [PASS] session_id={data['session_id']}")
    return data["session_id"]


def test_chat_message(session_id: str):
    """POST /chat/message → ask schema question, verify real domain names."""
    print("\n[4/4] POST /chat/message")
    resp = requests.post(
        f"{BASE_URL}/chat/message",
        json={
            "session_id": session_id,
            "message": "What tables/domains are available in this schema? List them all.",
            "persona": "technical",
        },
        timeout=120,
    )
    assert resp.status_code == 200, f"Chat failed: {resp.status_code} {resp.text}"
    data = resp.json()
    response_text = data["response"]

    # Verify actual domain names from the YAML appear
    expected_tables = ["RPT_AE", "RPT_SUBJECT_DISPOSITION", "RPT_LAB_INFORMATION"]
    found = [t for t in expected_tables if t in response_text.upper()]
    assert len(found) >= 2, (
        f"Expected at least 2 of {expected_tables} in response, "
        f"found {found}. Response: {response_text[:300]}"
    )
    print(f"  [PASS] Response references real domains: {found}")
    print(f"  [PASS] SQL={data.get('sql')}")
    print(f"  [PASS] PHI warning={data.get('phi_warning')}")
    return data


def main():
    """Run all smoke tests."""
    print("=" * 60)
    print("BACKEND SMOKE TEST")
    print("=" * 60)

    try:
        requests.get(f"{BASE_URL}/health", timeout=3)
    except requests.ConnectionError:
        print("[ERROR] Server not running at", BASE_URL)
        sys.exit(1)

    upload_data = test_upload()
    test_registry()
    session_id = test_new_session()
    test_chat_message(session_id)

    print("\n" + "=" * 60)
    print("ALL SMOKE TESTS PASSED")
    print("=" * 60)


if __name__ == "__main__":
    main()
