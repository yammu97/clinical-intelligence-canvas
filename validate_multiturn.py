"""
Phase 1 Validation: Multi-turn Container Persistence.

Steps:
1. Turn 1: Send schema question, capture container_id, write a temp file
2. Turn 2: Reuse container_id + full message history
3. Assert temp file still exists (filesystem persisted)
4. Assert Claude references prior context correctly
"""

import os
import sys
from dotenv import load_dotenv
import anthropic

load_dotenv()

API_KEY = os.getenv("ANTHROPIC_API_KEY")
MODEL = os.getenv("MODEL_NAME", "claude-opus-4-6")
SCHEMA_PATH = os.path.join(os.path.dirname(__file__), "clinical_trial_sdtm_schema.yaml")

BETAS = [
    "code-execution-2025-08-25",
    "skills-2025-10-02",
    "files-api-2025-04-14",
]


def upload_file(client: anthropic.Anthropic) -> str:
    """Upload schema YAML to Anthropic Files API.

    Args:
        client: Anthropic client instance.

    Returns:
        file_id from the Files API.
    """
    with open(SCHEMA_PATH, "rb") as f:
        file_obj = client.beta.files.upload(
            file=f,
            betas=["files-api-2025-04-14"],
        )
    print(f"[OK] Uploaded file: {file_obj.id}")
    return file_obj.id


def send_turn(client, messages, container_spec):
    """Send a message turn with pause_turn retry handling.

    Args:
        client: Anthropic client instance.
        messages: Full message history.
        container_spec: Container dict (with or without id).

    Returns:
        (response, updated_messages) tuple.
    """
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=4096,
        betas=BETAS,
        container=container_spec,
        messages=messages,
        tools=[{"type": "code_execution_20250825", "name": "code_execution"}],
    )

    container_id = response.container.id if response.container else None

    for i in range(5):
        if response.stop_reason != "pause_turn":
            break
        print(f"  [PAUSE_TURN] Retry {i + 1}...")
        messages.append({"role": "assistant", "content": response.content})
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=4096,
            betas=BETAS,
            container={"id": container_id},
            messages=messages,
            tools=[{"type": "code_execution_20250825", "name": "code_execution"}],
        )

    return response, container_id


def extract_text(response) -> str:
    """Extract all text blocks from a response.

    Args:
        response: Anthropic API response object.

    Returns:
        Concatenated text content.
    """
    parts = []
    for block in response.content:
        if hasattr(block, "text"):
            parts.append(block.text)
    return "\n".join(parts)


def main():
    """Run multi-turn persistence validation."""
    if not API_KEY:
        print("[ERROR] ANTHROPIC_API_KEY not set in .env")
        sys.exit(1)

    client = anthropic.Anthropic(api_key=API_KEY)

    print("=" * 60)
    print("PHASE 1 VALIDATION: Multi-turn Container Persistence")
    print("=" * 60)

    # Upload file first
    print("\n[Setup] Uploading schema file...")
    file_id = upload_file(client)

    # ── TURN 1 ──
    print("\n[Turn 1] Asking schema question + writing temp file...")
    turn1_messages = [
        {
            "role": "user",
            "content": [
                {"type": "container_upload", "file_id": file_id},
                {
                    "type": "text",
                    "text": (
                        "Do two things using code execution:\n"
                        "1. Parse the uploaded YAML file and tell me how many tables are in it, "
                        "and list the first 3 table names.\n"
                        "2. Write a file at /tmp/multiturn_test.txt with the content: "
                        "'PERSISTENCE_CHECK_12345'\n\n"
                        "After doing both, confirm by saying TURN1_COMPLETE."
                    ),
                },
            ],
        }
    ]

    response1, container_id = send_turn(client, turn1_messages, container_spec={})

    text1 = extract_text(response1)
    print(f"[Turn 1] container_id: {container_id}")
    print(f"[Turn 1] stop_reason: {response1.stop_reason}")
    print(f"\n--- Turn 1 Response ---\n{text1}\n---")

    assert container_id, "FAIL: No container_id returned in Turn 1"
    assert "TURN1_COMPLETE" in text1.upper() or "22" in text1 or "RPT_AE" in text1, \
        f"FAIL: Turn 1 did not complete expected tasks"
    print("\n[PASS] Turn 1: Got container_id and schema answer")

    # ── TURN 2 ──
    print("\n[Turn 2] Reusing container_id, checking persistence...")
    turn2_messages = list(turn1_messages)
    turn2_messages.append({"role": "assistant", "content": response1.content})
    turn2_messages.append(
        {
            "role": "user",
            "content": (
                "Do two things using code execution:\n"
                "1. Check if the file /tmp/multiturn_test.txt exists and print its contents.\n"
                "2. From our previous conversation, how many tables did you find in the schema? "
                "Name the first table.\n\n"
                "Format your final answer as:\n"
                "FILE_EXISTS: yes or no\n"
                "FILE_CONTENT: <content>\n"
                "TABLE_COUNT_RECALLED: <number>\n"
                "FIRST_TABLE_RECALLED: <name>"
            ),
        }
    )

    response2, _ = send_turn(
        client, turn2_messages, container_spec={"id": container_id}
    )

    text2 = extract_text(response2)
    print(f"[Turn 2] stop_reason: {response2.stop_reason}")
    print(f"\n--- Turn 2 Response ---\n{text2}\n---")

    # Parse Turn 2 results
    import re
    clean = re.sub(r"\*\*", "", text2)

    results = {}
    for line in clean.split("\n"):
        line = line.strip()
        for key in ["FILE_EXISTS", "FILE_CONTENT", "TABLE_COUNT_RECALLED", "FIRST_TABLE_RECALLED"]:
            if line.upper().startswith(key + ":"):
                results[key.lower()] = line.split(":", 1)[1].strip().strip("`")

    # Assertions
    print("\n" + "=" * 60)
    print("ASSERTIONS")
    print("=" * 60)

    # Filesystem persistence
    file_exists = results.get("file_exists", "").lower()
    assert "yes" in file_exists, f"FAIL: Temp file not found. Got: {file_exists}"
    print("[PASS] Filesystem persistence: /tmp/multiturn_test.txt exists across turns")

    file_content = results.get("file_content", "")
    assert "PERSISTENCE_CHECK_12345" in file_content, \
        f"FAIL: File content mismatch. Got: {file_content}"
    print("[PASS] File content preserved: PERSISTENCE_CHECK_12345")

    # Context persistence
    table_count = results.get("table_count_recalled", "")
    assert "22" in table_count, f"FAIL: Context lost. Table count recalled: {table_count}"
    print(f"[PASS] Context persistence: Claude recalled 22 tables")

    first_table = results.get("first_table_recalled", "")
    assert "RPT_SUBJECT_DISPOSITION" in first_table.upper(), \
        f"FAIL: First table recalled incorrectly: {first_table}"
    print(f"[PASS] Context persistence: Claude recalled first table correctly")

    print(f"\n# VALIDATED: container_id {container_id} persists filesystem and context across turns")
    print("\nAll multi-turn validations passed.")


if __name__ == "__main__":
    main()
