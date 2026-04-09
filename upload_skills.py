"""
Upload both custom skills to Anthropic Skills API and write IDs to .env.
"""

import os
import sys
from dotenv import load_dotenv
import anthropic

load_dotenv()

API_KEY = os.getenv("ANTHROPIC_API_KEY")
SKILLS_DIR = os.path.join(os.path.dirname(__file__), "skills")
ENV_PATH = os.path.join(os.path.dirname(__file__), ".env")

BETAS = ["skills-2025-10-02"]


def upload_skill(client: anthropic.Anthropic, skill_dir: str, display_title: str) -> str:
    """Upload a skill directory to the Skills API.

    Args:
        client: Anthropic client instance.
        skill_dir: Path to the skill directory containing SKILL.md.
        display_title: Human-readable title for the skill.

    Returns:
        skill_id: The created skill's ID.
    """
    # Build file tuples: (filename_with_dir_prefix, file_content, mime_type)
    dir_name = os.path.basename(skill_dir)
    file_tuples = []
    for fname in os.listdir(skill_dir):
        fpath = os.path.join(skill_dir, fname)
        if os.path.isfile(fpath):
            with open(fpath, "rb") as f:
                content = f.read()
            mime = "text/markdown" if fname.endswith(".md") else "text/x-python"
            file_tuples.append((f"{dir_name}/{fname}", content, mime))

    skill = client.beta.skills.create(
        display_title=display_title,
        files=file_tuples,
        betas=BETAS,
    )

    print(f"  [OK] Uploaded skill: {skill.id}")
    print(f"       Title: {display_title}")
    print(f"       Version: {skill.latest_version}")
    return skill.id


def update_env(key: str, value: str) -> None:
    """Add or update a key in the .env file.

    Args:
        key: Environment variable name.
        value: Environment variable value.
    """
    lines = []
    found = False
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, "r") as f:
            lines = f.readlines()

    new_lines = []
    for line in lines:
        if line.strip().startswith(f"{key}="):
            new_lines.append(f"{key}={value}\n")
            found = True
        else:
            new_lines.append(line)

    if not found:
        new_lines.append(f"{key}={value}\n")

    with open(ENV_PATH, "w") as f:
        f.writelines(new_lines)


def verify_skills(client: anthropic.Anthropic) -> None:
    """List all custom skills to verify uploads.

    Args:
        client: Anthropic client instance.
    """
    skills = client.beta.skills.list(source="custom", betas=BETAS)
    print("\n[Verification] Listed custom skills:")
    for s in skills.data:
        print(f"  - {s.id}: {s.display_title} (v{s.latest_version})")


def main():
    """Upload both skills and write IDs to .env."""
    if not API_KEY:
        print("[ERROR] ANTHROPIC_API_KEY not set in .env")
        sys.exit(1)

    client = anthropic.Anthropic(api_key=API_KEY)

    print("=" * 60)
    print("PHASE 2: Upload Skills")
    print("=" * 60)

    # Upload sdtm-knowledge
    print("\n[1/2] Uploading sdtm-knowledge skill...")
    knowledge_dir = os.path.join(SKILLS_DIR, "sdtm-knowledge")
    knowledge_id = upload_skill(client, knowledge_dir, "SDTM Knowledge")

    # Upload sdtm-sql
    print("\n[2/2] Uploading sdtm-sql skill...")
    sql_dir = os.path.join(SKILLS_DIR, "sdtm-sql")
    sql_id = upload_skill(client, sql_dir, "SDTM SQL")

    # Write to .env
    print("\n[Writing skill IDs to .env]")
    update_env("SKILL_ID_KNOWLEDGE", knowledge_id)
    update_env("SKILL_ID_SQL", sql_id)
    print(f"  SKILL_ID_KNOWLEDGE={knowledge_id}")
    print(f"  SKILL_ID_SQL={sql_id}")

    # Verify
    verify_skills(client)

    print("\nPhase 2 skill upload complete.")


if __name__ == "__main__":
    main()
