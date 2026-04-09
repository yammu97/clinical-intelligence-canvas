"""
Phase 1 Validation: File Injection via Anthropic Files API + Container.

Steps:
1. Upload clinical_trial_sdtm_schema.yaml via Files API
2. Send a message with container_upload content block
3. Ask Claude to discover the file path, list directory contents
4. Assert the file is readable and parseable as YAML
5. Print confirmed mount path
"""

import os
import sys
import json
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
        file_id: The uploaded file's ID.
    """
    with open(SCHEMA_PATH, "rb") as f:
        file_obj = client.beta.files.upload(
            file=f,
            betas=["files-api-2025-04-14"],
        )
    print(f"[OK] Uploaded file: {file_obj.id} ({file_obj.filename}, {file_obj.size_bytes} bytes)")
    return file_obj.id


def validate_injection(client: anthropic.Anthropic, file_id: str) -> dict:
    """Send message with container_upload and ask Claude to discover + parse the file.

    Args:
        client: Anthropic client instance.
        file_id: The uploaded file's ID.

    Returns:
        dict with container_id, mount_path, table_count, and table_names.
    """
    prompt = """I've uploaded a YAML file into this container. Please do the following steps using code execution:

1. Run: import os; print(os.listdir('/'))
2. Search the filesystem to find the uploaded YAML file (check /uploads, /home, /tmp, /var, / recursively)
3. Print the EXACT full path of the YAML file
4. Read the file and parse it with PyYAML
5. Print how many tables are defined under the 'tables' key
6. Print the first 3 table names

Return your findings in this exact format at the end:
MOUNT_PATH: <the exact path>
TABLE_COUNT: <number>
TABLES: <comma separated first 3 names>"""

    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=4096,
        betas=BETAS,
        container={},
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "container_upload", "file_id": file_id},
                    {"type": "text", "text": prompt},
                ],
            }
        ],
        tools=[{"type": "code_execution_20250825", "name": "code_execution"}],
    )

    # Handle pause_turn
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "container_upload", "file_id": file_id},
                {"type": "text", "text": prompt},
            ],
        }
    ]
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

    # Extract text from response
    full_text = ""
    for block in response.content:
        if hasattr(block, "text"):
            full_text += block.text + "\n"

    print(f"\n[RESPONSE] stop_reason={response.stop_reason}")
    print(f"[RESPONSE] container_id={container_id}")
    print(f"\n--- Claude's Full Response ---\n{full_text}\n---")

    # Parse structured output — Claude may use markdown bold **KEY:** or plain KEY:
    import re
    result = {"container_id": container_id, "raw_response": full_text}
    for line in full_text.split("\n"):
        line = line.strip()
        # Strip markdown bold markers
        clean = re.sub(r"\*\*", "", line)
        if clean.startswith("MOUNT_PATH:"):
            result["mount_path"] = clean.split(":", 1)[1].strip().strip("`")
        elif clean.startswith("TABLE_COUNT:"):
            result["table_count"] = clean.split(":", 1)[1].strip()
        elif clean.startswith("TABLES:"):
            result["table_names"] = clean.split(":", 1)[1].strip()

    return result


def main():
    """Run file injection validation."""
    if not API_KEY:
        print("[ERROR] ANTHROPIC_API_KEY not set in .env")
        sys.exit(1)

    if not os.path.exists(SCHEMA_PATH):
        print(f"[ERROR] Schema file not found: {SCHEMA_PATH}")
        sys.exit(1)

    client = anthropic.Anthropic(api_key=API_KEY)

    print("=" * 60)
    print("PHASE 1 VALIDATION: File Injection")
    print("=" * 60)

    # Step 1: Upload
    print("\n[Step 1] Uploading schema file...")
    file_id = upload_file(client)

    # Step 2-5: Inject + Discover + Parse
    print("\n[Step 2-5] Injecting file into container and validating...")
    result = validate_injection(client, file_id)

    # Assertions
    print("\n" + "=" * 60)
    print("ASSERTIONS")
    print("=" * 60)

    mount_path = result.get("mount_path")
    table_count = result.get("table_count")
    table_names = result.get("table_names")

    assert mount_path, f"FAIL: Could not determine mount path. Response: {result.get('raw_response', '')[:200]}"
    print(f"[PASS] Mount path discovered: {mount_path}")

    assert table_count, "FAIL: Could not determine table count"
    count = int(table_count)
    assert count == 22, f"FAIL: Expected 22 tables, got {count}"
    print(f"[PASS] Table count: {count} (expected 22)")

    assert table_names, "FAIL: Could not extract table names"
    print(f"[PASS] First tables: {table_names}")

    print(f"\n[PASS] Container ID: {result['container_id']}")
    print(f"\n# VALIDATED: injected files mount at {mount_path}")
    print("\nAll file injection validations passed.")


if __name__ == "__main__":
    main()
