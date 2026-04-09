# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Project Is

A clinical trial data assistant that lets users query SDTM datasets through natural conversation. Built on Anthropic's Agent Skills API (beta) with a FastAPI backend and React frontend. Non-technical users ask questions in plain English; the system generates SQL, validates it, and requires user confirmation before execution against a read-only Postgres database.

## Commands

```bash
# Run all tests (66 tests)
python3 -m pytest backend/tests/ -v

# Run a single test file
python3 -m pytest backend/tests/test_skill_runner.py -v

# Run a single test
python3 -m pytest backend/tests/test_skill_runner.py::test_classify_intent_greetings -v

# Start backend (dev)
uvicorn backend.main:app --reload

# Upload/update skills to Anthropic Skills API
# For FIRST upload (creates new skills, writes IDs to .env):
python3 upload_skills.py
# For SUBSEQUENT uploads (new version of existing skills):
python3 -c "
import os; from dotenv import load_dotenv; import anthropic; load_dotenv()
client = anthropic.Anthropic(api_key=os.getenv('ANTHROPIC_API_KEY'))
BETAS = ['skills-2025-10-02']
def upload(sid, sdir):
    tuples = []
    dn = os.path.basename(sdir)
    for f in os.listdir(sdir):
        fp = os.path.join(sdir, f)
        if os.path.isfile(fp):
            with open(fp,'rb') as fh: c = fh.read()
            tuples.append((f'{dn}/{f}', c, 'text/markdown' if f.endswith('.md') else 'text/x-python'))
    r = client.beta.skills.versions.create(skill_id=sid, files=tuples, betas=BETAS)
    print(f'{sid} -> v{r.version}')
upload(os.getenv('SKILL_ID_KNOWLEDGE'), 'skills/sdtm-knowledge')
upload(os.getenv('SKILL_ID_SQL'), 'skills/sdtm-sql')
"

# Smoke test (requires running backend + valid .env)
python3 smoke_test.py
```

## Architecture

### End-to-End Flow

```
User message → FastAPI router (chat.py)
  → skill_runner.run_chat_turn()
    → _classify_intent()          # "general" (greeting) or "query"
    → model selection              # Haiku for greetings, Sonnet for queries
    → _build_messages()            # history + persona hint + file injection (first turn only)
    → _send_with_pause_handling()  # Anthropic API with skills + code_execution tool
    → _extract_text() / _extract_sql()
    → validate_sql() / detect_phi()
    → Return with awaiting_confirmation=True (SQL never auto-executed)

User confirms ("yes", "run it", etc.)
  → execute_pending_sql()
    → db_executor.execute_query()  # Read-only Postgres
    → _summarize_results()         # Haiku generates plain English summary
    → Return results + summary
```

### Key Service Files

| File | Role |
|------|------|
| `backend/services/skill_runner.py` | **Main orchestrator.** Intent classification, API calls, SQL extraction/stripping, result summarization. This is where most logic lives. |
| `backend/services/session_manager.py` | In-memory session store. History append, trimming (summarize-then-drop oldest), container ID tracking. |
| `backend/services/guardrail.py` | SQL validation (SELECT-only via sqlparse) and PHI column detection. |
| `backend/services/db_executor.py` | Read-only Postgres execution with timeout and row limit. |
| `backend/services/file_registry.py` | JSON file mapping account/study to Anthropic file_ids. Hierarchical: study-level overrides account-level. |
| `backend/services/files_api.py` | Anthropic Files API upload with retry. |

### Skills (uploaded to Anthropic, run inside container)

| Skill | Files | Purpose |
|-------|-------|---------|
| `sdtm-knowledge` | `SKILL.md` + `schema_reader.py` | Schema structure questions ("what columns exist?"). Reads injected YAML. |
| `sdtm-sql` | `SKILL.md` + `sql_validator.py` | SQL generation. Produces `<sql>...</sql>` blocks. Validates before returning. |

The model chooses which skill to use based on the question. Both skills are attached on "query" intent turns only.

### Container & File Injection

- **First query turn**: Schema YAML injected via `{"type": "container_upload", "file_id": ...}`. Container created, ID returned.
- **Subsequent turns**: Container reused via `{"id": container_id}`. Filesystem and context persist. No re-injection needed.
- **Greeting turns**: No container, no skills, no file injection. Uses Haiku directly.
- Files mount at `/files/input/{hash}/{filename}` inside the container (via `$INPUT_DIR`).

### Two-Phase SQL Execution

SQL is **never auto-executed**. The flow is:
1. Model generates SQL → backend validates → returns to user with `awaiting_confirmation=True`
2. User confirms → `execute_pending_sql()` runs it against Postgres → Haiku summarizes results in plain English

### History Management

- History stored as message dicts (user/assistant pairs) in `session.history`
- When `turn_count > MAX_HISTORY_TURNS` (default 10): oldest messages summarized via Haiku, then dropped. Last 3 exchanges kept.
- Summary prepended to next API call as a synthetic user/assistant pair.

## Personas & SQL Stripping

Two personas: `NON_TECHNICAL` (default) and `TECHNICAL`.

For non-technical users:
- SQL blocks (`<sql>...</sql>`) are stripped from the visible response via regex in `run_chat_turn()`
- SQL still extracted and returned in `result["sql"]` for the backend/frontend to use
- After execution, Haiku generates a plain English summary instead of "Returned N rows"

For technical users:
- Full response including SQL tags shown as-is

## Pause Turn Handling

The Anthropic API returns `stop_reason="pause_turn"` when code execution is running inside the container. The `_send_with_pause_handling()` function retries up to 5 times, appending the assistant's partial response to messages before resending.

## Important Patterns to Follow

### When modifying SKILL.md files
- After editing, upload new versions (see Commands above). Runtime uses `"version": "latest"` so changes take effect immediately.
- `upload_skills.py` only works for first-time creation. For updates, use `client.beta.skills.versions.create()` with the existing skill ID from `.env`.

### When modifying skill_runner.py
- `_extract_text()` returns the LAST text block only (model narrates between code executions; only the final block is the real answer).
- `_extract_sql()` and the SQL stripping regex both look for `<sql>...</sql>` tags — keep these in sync.
- History gets the raw `text` (with SQL tags intact) via `append_turn()`, even though `display_text` (stripped) goes to the user. This ensures the model sees its own SQL in subsequent turns.

### When adding greeting/confirmation phrases
- Greetings are normalized with `re.sub(r'[^a-z0-9\s]', '', message.lower()).strip()` — strips ALL punctuation and special characters.
- Confirmations use `message.strip().lower().rstrip("!.")` — different normalization (only strips trailing `!` and `.`).
- Both use exact set membership, not substring matching.

### When writing tests
- `test_skill_runner.py` uses `_make_mock_response(text, container_id)` helper to build mock API responses.
- The `reset_state` fixture (autouse) clears `skill_runner._client` and `session_manager._sessions` between tests.
- Mock the Anthropic client via `@patch.object(skill_runner, "_get_client")` — returns a MagicMock whose `beta.messages.create` you control.
- For `_summarize_results` tests, mock `client.messages.create` (not `beta.messages.create` — summarization uses the non-beta API).

## Known Gotchas

1. **Data vs Schema**: "What columns exist?" → Knowledge skill. "List all studies" → SQL skill. The system prompt explicitly maps "list", "count", data requests to SQL.
2. **File injection only on first query turn**: Check is `intent == "query" and not session_state.container_id`. Injecting again on a reused container causes errors.
3. **Model fabricates "no connected database"**: The model sometimes tries to execute SQL inside its sandbox. SYSTEM_PROMPT and SKILL.md both explicitly say "You generate SQL. The system executes it externally."
4. **Refinement context label matters**: Using "Previous SQL for refinement:" caused the model to lazily copy the query. Changed to "Last executed query (for reference only):" to encourage fresh thinking.
5. **Model narrates internal process**: Despite instructions, the model sometimes says things like "The query is SELECT-only with the required access filter." Both SYSTEM_PROMPT and SKILL.md have explicit prohibitions with Bad/Good examples.

## Environment Variables (.env)

Required: `ANTHROPIC_API_KEY`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `SKILL_ID_KNOWLEDGE`, `SKILL_ID_SQL`

See `backend/config.py` for all variables and defaults. Skill IDs are written by `upload_skills.py` on first upload.

## API Endpoints

```
GET  /health                → {"status": "ok"}
POST /admin/upload          → Upload YAML schema (form: account_id, study_id?, file)
GET  /admin/registry        → List all registered files
POST /chat/session/new      → Create session (body: account_id, study_id?)
POST /chat/message          → Send message (body: session_id, message, persona?)
```
