# Feedback Loop Design — Learning from User Interactions

## Context

The Clinical Intelligence Canvas uses an LLM agent to generate SQL from natural language. Accuracy improves with better context. This document captures the design for a feedback loop system that learns from user interactions over time.

**Design date:** 2026-04-06  
**Status:** Design brainstorm — not yet implemented  
**Research sources:** Snowflake Cortex Analyst, Databricks Genie, LangSmith, Vanna.ai, Wren AI, academic papers (arXiv 2511.10674, FISQL/EDBT 2025, AgentSM 2601.15709)

---

## Industry Consensus

### Nobody auto-learns from raw feedback

| System | Auto-learns from thumbs-up? | Quality gate |
|--------|----------------------------|-------------|
| Snowflake Cortex | No. Suggestions from usage, human must accept/edit/dismiss | Frequency + novelty + complexity filter |
| Databricks Genie | No. "Behavior does not change based on user feedback alone" | Editor review + 100 instruction limit |
| Vanna.ai | Yes (one-click save to vector store) | None — warns about quality degradation in multi-user |
| LangSmith | Semi. Online evaluators can auto-add to datasets | RAGAS score thresholds + annotation queues |

**Takeaway:** In regulated clinical environments, auto-learning is dangerous. Human review is the quality gate.

---

## Core Principle: Not All Thumbs-Up Are Equal

### Snowflake's filtering criteria (gold standard)
1. **Frequency** — commonly asked question (not a one-off)
2. **Novelty** — no similar verified query already exists in the store
3. **Complexity** — trivial single-table SELECTs are discarded (don't improve the model)

### Additional clinical criteria
4. **Correctness signal strength** — thumbs-up from a biostatistician > casual user
5. **Clinical criticality** — safety queries (AE counts, Hy's Law) > exploratory queries
6. **Multi-table/join involvement** — queries touching 2+ tables are more error-prone and more valuable

---

## What to Store: Reasoning > Raw SQL

Academic finding (arXiv 2511.10674 — "Continual Learning of Domain Knowledge from Human Feedback"):

> "Procedural knowledge" (storing WHY a correction was made as step-by-step reasoning) outperforms "episodic memory" (storing raw Q-SQL pairs). The reasoning generalizes; the raw SQL doesn't.

### Bad: store raw pair
```json
{
  "question": "AE count by arm",
  "sql": "SELECT arm, COUNT(DISTINCT usubjid) FROM RPT_AE WHERE access_type='blind' GROUP BY arm"
}
```

### Good: store reasoning + pair
```json
{
  "question": "AE count by arm",
  "sql": "SELECT arm, COUNT(DISTINCT usubjid) ...",
  "reasoning": "Use COUNT(DISTINCT usubjid) not COUNT(*). Clinical teams always mean subject incidence, not event count. Denominator should come from RPT_SUBJECT_DETAIL for enrolled subjects.",
  "corrective_rule": "When counting AEs, NEVER use COUNT(*). Always COUNT(DISTINCT) by subject."
}
```

---

## Dual Memory Architecture

Emerging pattern across Wren AI, LangSmith, and academic research:

| Layer | What | How used | Example |
|-------|------|----------|---------|
| **Verified Q-SQL pairs** | Correct question→SQL mappings | Retrieved by similarity, injected as few-shot | "How many subjects had SAEs?" → correct SQL |
| **Corrective instructions** | Rules extracted from corrections | Always in system prompt as guardrails | "When counting AEs, use DISTINCT subjects not COUNT(*)" |

### Why two layers?
- **Q-SQL pairs** help with SIMILAR questions (retrieval-based)
- **Corrective instructions** help with ALL questions (always-on rules)
- A correction to one query can generate a rule that prevents errors across many queries

---

## Feedback Flow Design

```
User asks question
    → LLM generates SQL
    → SQL executes
    → User sees results
        │
        ├── 👍 Thumbs up
        │     │
        │     └── Filter: Is this worth storing?
        │           ├── Complex (multi-table, aggregation, clinical logic)? 
        │           ├── Novel (no similar verified query exists)?
        │           ├── Frequent (asked before by others)?
        │           │
        │           ├── YES to 2+ criteria → Queue for editor review
        │           └── NO → Discard (log for analytics only)
        │
        ├── 👎 Thumbs down / negative sentiment
        │     │
        │     ├── User provides correction → Store correction + reasoning
        │     ├── User rephrases question → Compare old vs new SQL for implicit correction
        │     └── No correction → Flag for manual review
        │
        └── No feedback (silent)
              └── Log for frequency analysis only
```

### Thumbs-down is MORE valuable than thumbs-up
- Corrections teach the system what NOT to do
- LangSmith pattern: auto-generate "a corrective instruction that would have prevented the error"
- Example: User says "wrong, you counted events not subjects" → system generates rule: "For AE incidence, always use COUNT(DISTINCT usubjid), never COUNT(*)"

---

## Retrieval Strategy

### Current state (POC)
- 6 static few-shot examples in agent system prompt
- Schema YAML with column descriptions and sample_values
- No dynamic retrieval

### Target state (production)
- **Vector store** (ChromaDB or Qdrant) with embedded Q-SQL pairs
- On each new question: retrieve top-3 most similar verified queries
- Inject as dynamic few-shot alongside the static examples
- Corrective instructions stay in system prompt (always-on)

### Similarity matching
- Embed questions using the same model (or a smaller embedding model)
- Filter to same study/domain first (narrow the search space)
- Select by cosine similarity, deduplicate near-identical queries

---

## Staleness Prevention

| Strategy | When | How |
|----------|------|-----|
| **Schema coupling** | Snowflake uses logical names, not physical | Our YAML already decouples via descriptions |
| **Benchmark re-evaluation** | Databricks: 500 questions per space | Run stored queries periodically, flag failures |
| **TTL / decay** | When schema changes | Mark verified queries with schema version, invalidate on change |
| **Human review** | Ongoing | Dashboard showing flagged/stale queries for editor action |

---

## Clinical-Specific Considerations

1. **Regulatory sensitivity** — wrong SQL in safety reporting can have serious consequences. Quality gate MUST involve domain expert review, not just automated filtering.
2. **Study-specific encoding** — `aetoxgr` values vary across studies ("GRADE 3" vs "3" vs "Severe"). Verified queries should be tagged with study context.
3. **Access control** — verified queries may contain study-specific patterns. Multi-tenant isolation needed.
4. **Audit trail** — who verified what, when. Required for GxP compliance.

---

## Implementation Phases

### Phase 1: Logging (minimal effort, do soon)
- Log all Q-SQL-feedback tuples to `feedback_log.json`
- Capture: question, generated SQL, executed (yes/no), row count, thumbs (up/down/none), user correction text (if any), timestamp, study_id
- No auto-learning. Just collect data for analysis.

### Phase 2: Manual curation (moderate effort)
- Admin page to review logged interactions
- Filter by thumbs-down, high-complexity queries
- One-click "Add as verified query" or "Add as corrective instruction"
- Verified queries stored in `verified_queries.json`, injected into prompt

### Phase 3: Dynamic retrieval (significant effort)
- Vector store for verified Q-SQL pairs
- Top-K retrieval per question
- Auto-generate corrective instructions from thumbs-down via LLM
- Benchmark evaluation suite

---

## References

- Snowflake Cortex Analyst VQR: https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-analyst/verified-query-repository
- Databricks Genie Trusted Assets: https://docs.databricks.com/aws/en/genie/trusted-assets
- Vanna.ai Training: https://vanna.ai/docs/placeholder/training
- Wren AI Feedback Loops: https://www.getwren.ai/post/beyond-text-to-sql-why-feedback-loops-and-memory-layers-are-the-future-of-genbi
- LangSmith Evaluation: https://www.langchain.com/langsmith/evaluation
- Continual Learning from Feedback (arXiv 2511.10674)
- FISQL Interactive Feedback (EDBT 2025)
- AgentSM Semantic Memory (arXiv 2601.15709)
