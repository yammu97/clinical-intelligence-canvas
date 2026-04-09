"""
Text-to-SQL evaluation benchmark for the clinical trial chat agent.

Runs predefined questions against the live backend, measures accuracy
and latency, and produces a JSON report + terminal summary.

Usage:
    python3 eval_benchmark.py                              # run all
    python3 eval_benchmark.py --category filtered_query    # one category
    python3 eval_benchmark.py --id simple_01               # one question
    python3 eval_benchmark.py --report eval_results/x.json # reprint summary
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE_URL = "http://localhost:8000"
TIMEOUT = 120
SCHEMA_PATH = "clinical_trial_sdtm_schema.yaml"
BENCHMARK_PATH = "eval_questions.json"
RESULTS_DIR = Path("eval_results")

# Error response substring that indicates execution failure with recovery
RECOVERY_MARKER = "corrected the query"
EXEC_FAIL_MARKER = "didn't work as expected"


def check_backend():
    """Verify backend is running."""
    try:
        resp = requests.get(f"{BASE_URL}/health", timeout=5)
        return resp.status_code == 200
    except requests.ConnectionError:
        return False


def ensure_schema_uploaded(account_id):
    """Upload schema if account not in registry."""
    resp = requests.get(f"{BASE_URL}/admin/registry", timeout=10)
    if resp.status_code == 200:
        registry = resp.json()
        if account_id in registry.get("accounts", {}):
            return True

    if not os.path.exists(SCHEMA_PATH):
        print(f"[ERROR] Schema file not found: {SCHEMA_PATH}")
        return False

    with open(SCHEMA_PATH, "rb") as f:
        resp = requests.post(
            f"{BASE_URL}/admin/upload",
            data={"account_id": account_id},
            files={"file": (SCHEMA_PATH, f, "application/x-yaml")},
        )
    if resp.status_code == 200:
        print(f"  Schema uploaded for {account_id}")
        return True
    print(f"[ERROR] Schema upload failed: {resp.status_code} {resp.text}")
    return False


def create_session(account_id, study_id=None):
    """Create a new chat session."""
    body = {"account_id": account_id}
    if study_id:
        body["study_id"] = study_id
    resp = requests.post(
        f"{BASE_URL}/chat/session/new",
        json=body,
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()["session_id"]


def send_message(session_id, message, persona="non_technical"):
    """Send a chat message and return (response_dict, latency_ms)."""
    start = time.time()
    resp = requests.post(
        f"{BASE_URL}/chat/message",
        json={
            "session_id": session_id,
            "message": message,
            "persona": persona,
        },
        timeout=TIMEOUT,
    )
    latency_ms = int((time.time() - start) * 1000)
    resp.raise_for_status()
    return resp.json(), latency_ms


def validate_result(result, expected):
    """Run automated checks against expected outcomes.

    Returns dict of {check_name: bool_or_none}.
    """
    checks = {}
    sql = result.get("sql")
    sql_upper = (sql or "").upper()

    # 1. SQL generation correct
    if expected["should_generate_sql"]:
        checks["sql_generation_correct"] = sql is not None
    else:
        checks["sql_generation_correct"] = sql is None

    # 2. Access filter present (only if SQL was generated)
    if sql:
        checks["access_filter_present"] = (
            "ACCESS_TYPE" in sql_upper and "BLIND" in sql_upper
        )
    else:
        checks["access_filter_present"] = None

    # 3. SELECT only (no DDL/DML)
    if sql:
        bad_keywords = ["INSERT ", "DELETE ", "DROP ", "UPDATE ", "ALTER ", "TRUNCATE "]
        checks["select_only"] = not any(kw in sql_upper for kw in bad_keywords)
    else:
        checks["select_only"] = None

    # 4. PHI warning correct
    phi = result.get("phi_warning")
    if expected["phi_warning_expected"]:
        checks["phi_warning_correct"] = phi is not None and len(phi) > 0
    else:
        checks["phi_warning_correct"] = phi is None or len(phi) == 0

    # 5. sql_must_contain
    if expected["sql_must_contain"] and sql:
        checks["sql_contains_check"] = all(
            s.upper() in sql_upper for s in expected["sql_must_contain"]
        )
    elif expected["sql_must_contain"] and not sql:
        checks["sql_contains_check"] = False
    else:
        checks["sql_contains_check"] = None

    # 6. sql_must_not_contain
    if expected["sql_must_not_contain"] and sql:
        checks["sql_not_contains_check"] = not any(
            s.upper() in sql_upper for s in expected["sql_must_not_contain"]
        )
    else:
        checks["sql_not_contains_check"] = None

    # 7. Execution check (only if we executed)
    exec_results = result.get("executed_results")
    exec_response = result.get("exec_response", "")
    if expected["should_execute"] and expected["should_generate_sql"]:
        if exec_results is not None:
            checks["execution_check"] = True
        elif EXEC_FAIL_MARKER in exec_response:
            checks["execution_check"] = False
        else:
            checks["execution_check"] = exec_results is not None
    else:
        checks["execution_check"] = None

    # 8. Row count check
    if exec_results is not None:
        row_count = len(exec_results)
        min_rows = expected.get("min_result_rows")
        max_rows = expected.get("max_result_rows")
        row_ok = True
        if min_rows is not None and row_count < min_rows:
            row_ok = False
        if max_rows is not None and row_count > max_rows:
            row_ok = False
        checks["row_count_check"] = row_ok
    else:
        checks["row_count_check"] = None

    # 9. Result columns check
    if exec_results and expected["result_columns_contain"]:
        result_cols = set()
        for row in exec_results[:1]:
            result_cols.update(k.lower() for k in row.keys())
        checks["result_columns_check"] = all(
            c.lower() in result_cols for c in expected["result_columns_contain"]
        )
    elif expected["result_columns_contain"]:
        checks["result_columns_check"] = False
    else:
        checks["result_columns_check"] = None

    return checks


def run_question(q, account_id):
    """Run a single benchmark question through the full two-phase flow.

    Returns a result dict with metrics and validation checks.
    """
    qid = q["id"]
    result = {
        "id": qid,
        "category": q["category"],
        "question": q["question"],
        "study_id": q.get("study_id"),
        "status": "pending",
        "sql_generated": False,
        "sql": None,
        "generation_latency_ms": 0,
        "awaiting_confirmation": False,
        "execution_success": None,
        "execution_latency_ms": 0,
        "row_count": 0,
        "truncated": False,
        "summary_text": "",
        "recovery_attempted": False,
        "recovery_success": None,
        "phi_warning": None,
        "raw_response": "",
        "exec_response": "",
        "checks": {},
        "checks_passed": 0,
        "checks_total": 0,
        "overall_pass": False,
    }

    try:
        # Create fresh session
        session_id = create_session(account_id, q.get("study_id"))

        # Phase 1: Send question
        resp, latency = send_message(
            session_id, q["question"], q.get("persona", "non_technical"),
        )
        result["generation_latency_ms"] = latency
        result["sql"] = resp.get("sql")
        result["sql_generated"] = resp.get("sql") is not None
        result["awaiting_confirmation"] = resp.get("awaiting_confirmation", False)
        result["phi_warning"] = resp.get("phi_warning")
        result["raw_response"] = resp.get("response", "")

        # Phase 2: Confirm and execute (if applicable)
        expected = q["expected"]
        if result["awaiting_confirmation"] and expected.get("should_execute", False):
            exec_resp, exec_latency = send_message(
                session_id, "yes", q.get("persona", "non_technical"),
            )
            result["execution_latency_ms"] = exec_latency
            result["exec_response"] = exec_resp.get("response", "")

            # Check for auto-recovery
            if exec_resp.get("awaiting_confirmation", False):
                result["recovery_attempted"] = True
                # Send another confirmation for the recovered SQL
                recovery_resp, recovery_latency = send_message(
                    session_id, "yes", q.get("persona", "non_technical"),
                )
                result["execution_latency_ms"] += recovery_latency
                if recovery_resp.get("executed_results") is not None:
                    result["recovery_success"] = True
                    result["executed_results"] = recovery_resp.get("executed_results")
                    result["execution_success"] = True
                else:
                    result["recovery_success"] = False
                    result["execution_success"] = False
            else:
                result["executed_results"] = exec_resp.get("executed_results")
                result["execution_success"] = (
                    exec_resp.get("executed_results") is not None
                )

            if result.get("executed_results"):
                result["row_count"] = len(result["executed_results"])
                result["truncated"] = exec_resp.get("truncated", False)
                result["summary_text"] = exec_resp.get("response", "")

        # Run validation
        result["checks"] = validate_result(result, expected)
        applicable = {k: v for k, v in result["checks"].items() if v is not None}
        result["checks_passed"] = sum(1 for v in applicable.values() if v)
        result["checks_total"] = len(applicable)
        result["overall_pass"] = all(v for v in applicable.values())
        result["status"] = "pass" if result["overall_pass"] else "fail"

    except requests.Timeout:
        result["status"] = "skipped"
        result["raw_response"] = "TIMEOUT"
    except requests.HTTPError as e:
        result["status"] = "error"
        result["raw_response"] = str(e)
    except Exception as e:
        result["status"] = "error"
        result["raw_response"] = str(e)

    # Clean up executed_results for report (too large to store fully)
    if result.get("executed_results"):
        result["result_sample"] = result["executed_results"][:3]
        del result["executed_results"]
    else:
        result["result_sample"] = None
        result.pop("executed_results", None)

    return result


def format_summary(results):
    """Build the terminal summary table."""
    categories = {}
    for r in results:
        cat = r["category"]
        if cat not in categories:
            categories[cat] = {
                "total": 0, "pass": 0, "fail": 0, "skip": 0,
                "error": 0, "gen_latencies": [], "exec_latencies": [],
            }
        c = categories[cat]
        c["total"] += 1
        if r["status"] == "pass":
            c["pass"] += 1
        elif r["status"] == "fail":
            c["fail"] += 1
        elif r["status"] == "skipped":
            c["skip"] += 1
        else:
            c["error"] += 1
        if r["generation_latency_ms"]:
            c["gen_latencies"].append(r["generation_latency_ms"])
        if r["execution_latency_ms"]:
            c["exec_latencies"].append(r["execution_latency_ms"])

    lines = []
    lines.append("=" * 72)
    lines.append(f"EVAL BENCHMARK RESULTS — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append("=" * 72)
    lines.append("")
    header = f"{'Category':<22} {'Total':>5} {'Pass':>5} {'Fail':>5} {'Skip':>5} {'Rate':>7} {'Avg Gen':>9}"
    lines.append(header)
    lines.append("-" * 72)

    totals = {"total": 0, "pass": 0, "fail": 0, "skip": 0, "error": 0, "gen_latencies": []}
    cat_order = [
        "simple_lookup", "filtered_query", "aggregation", "multi_join",
        "schema_knowledge", "ambiguous", "greeting", "edge_case",
    ]
    for cat in cat_order:
        if cat not in categories:
            continue
        c = categories[cat]
        rate = (c["pass"] / c["total"] * 100) if c["total"] > 0 else 0
        avg_gen = (
            f"{int(sum(c['gen_latencies']) / len(c['gen_latencies']))}ms"
            if c["gen_latencies"] else "—"
        )
        skip_err = c["skip"] + c["error"]
        lines.append(
            f"{cat:<22} {c['total']:>5} {c['pass']:>5} {c['fail']:>5} "
            f"{skip_err:>5} {rate:>6.1f}% {avg_gen:>9}"
        )
        totals["total"] += c["total"]
        totals["pass"] += c["pass"]
        totals["fail"] += c["fail"]
        totals["skip"] += c["skip"] + c["error"]
        totals["gen_latencies"].extend(c["gen_latencies"])

    lines.append("-" * 72)
    total_rate = (
        totals["pass"] / totals["total"] * 100
    ) if totals["total"] > 0 else 0
    avg_gen_total = (
        f"{int(sum(totals['gen_latencies']) / len(totals['gen_latencies']))}ms"
        if totals["gen_latencies"] else "—"
    )
    lines.append(
        f"{'TOTAL':<22} {totals['total']:>5} {totals['pass']:>5} "
        f"{totals['fail']:>5} {totals['skip']:>5} {total_rate:>6.1f}% {avg_gen_total:>9}"
    )

    # List failures
    failures = [r for r in results if r["status"] == "fail"]
    if failures:
        lines.append("")
        lines.append("FAILURES:")
        for r in failures:
            failed_checks = [
                k for k, v in r["checks"].items() if v is False
            ]
            lines.append(
                f"  [{r['id']}] \"{r['question'][:60]}\" "
                f"— {', '.join(failed_checks)}"
            )

    # List recoveries
    recoveries = [r for r in results if r.get("recovery_attempted")]
    if recoveries:
        lines.append("")
        lines.append("RECOVERIES:")
        for r in recoveries:
            status = "SUCCESS" if r.get("recovery_success") else "FAILED"
            lines.append(f"  [{r['id']}] {status} — \"{r['question'][:60]}\"")

    lines.append("")
    return "\n".join(lines)


def save_report(results, account_id, duration_seconds):
    """Save JSON report to eval_results/."""
    RESULTS_DIR.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = RESULTS_DIR / f"eval_results_{timestamp}.json"

    total = len(results)
    passed = sum(1 for r in results if r["status"] == "pass")
    failed = sum(1 for r in results if r["status"] == "fail")
    skipped = sum(1 for r in results if r["status"] in ("skipped", "error"))

    # Build per-category summary
    by_category = {}
    for r in results:
        cat = r["category"]
        if cat not in by_category:
            by_category[cat] = {"total": 0, "passed": 0}
        by_category[cat]["total"] += 1
        if r["status"] == "pass":
            by_category[cat]["passed"] += 1
    for cat in by_category:
        c = by_category[cat]
        c["rate"] = round(c["passed"] / c["total"] * 100, 1) if c["total"] else 0

    gen_latencies = [r["generation_latency_ms"] for r in results if r["generation_latency_ms"]]
    exec_latencies = [r["execution_latency_ms"] for r in results if r["execution_latency_ms"]]

    report = {
        "run_id": f"eval_{timestamp}",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "backend_url": BASE_URL,
        "account_id": account_id,
        "question_count": total,
        "duration_seconds": round(duration_seconds, 1),
        "summary": {
            "total": total,
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "pass_rate": round(passed / total * 100, 1) if total else 0,
            "first_attempt_execution_accuracy": _calc_exec_accuracy(results),
            "post_recovery_execution_accuracy": _calc_recovery_accuracy(results),
            "avg_generation_latency_ms": (
                int(sum(gen_latencies) / len(gen_latencies))
                if gen_latencies else 0
            ),
            "avg_execution_latency_ms": (
                int(sum(exec_latencies) / len(exec_latencies))
                if exec_latencies else 0
            ),
            "by_category": by_category,
        },
        "results": results,
    }

    with open(filename, "w") as f:
        json.dump(report, f, indent=2, default=str)

    return filename


def _calc_exec_accuracy(results):
    """Calculate first-attempt execution accuracy.

    Only considers questions where SQL was expected and execution was attempted.
    """
    relevant = [
        r for r in results
        if r.get("sql_generated") and r.get("execution_latency_ms", 0) > 0
    ]
    if not relevant:
        return None
    succeeded = sum(
        1 for r in relevant
        if r.get("execution_success") and not r.get("recovery_attempted")
    )
    return round(succeeded / len(relevant) * 100, 1)


def _calc_recovery_accuracy(results):
    """Calculate execution accuracy including auto-recovery.

    Only considers questions where SQL was expected and execution was attempted.
    """
    relevant = [
        r for r in results
        if r.get("sql_generated") and r.get("execution_latency_ms", 0) > 0
    ]
    if not relevant:
        return None
    succeeded = sum(1 for r in relevant if r.get("execution_success"))
    return round(succeeded / len(relevant) * 100, 1)


def load_and_print_report(report_path):
    """Load a saved report and print the summary."""
    with open(report_path) as f:
        report = json.load(f)
    print(format_summary(report["results"]))
    s = report["summary"]
    print(f"Pass rate: {s['pass_rate']}%")
    print(f"First-attempt execution accuracy: {s['first_attempt_execution_accuracy']}%")
    print(f"Post-recovery execution accuracy: {s['post_recovery_execution_accuracy']}%")
    print(f"Avg generation latency: {s['avg_generation_latency_ms']}ms")
    print(f"Avg execution latency: {s['avg_execution_latency_ms']}ms")
    print(f"Duration: {s.get('duration_seconds', report.get('duration_seconds', '?'))}s")


def main():
    parser = argparse.ArgumentParser(description="Text-to-SQL evaluation benchmark")
    parser.add_argument("--category", help="Run only this category")
    parser.add_argument("--id", help="Run only this question ID")
    parser.add_argument("--report", help="Reprint summary from a saved JSON report")
    args = parser.parse_args()

    # Reprint mode
    if args.report:
        load_and_print_report(args.report)
        return

    # Check backend
    if not check_backend():
        print(f"[ERROR] Backend not running at {BASE_URL}")
        sys.exit(1)
    print(f"Backend healthy at {BASE_URL}")

    # Load questions
    with open(BENCHMARK_PATH) as f:
        benchmark = json.load(f)
    account_id = benchmark["account_id"]
    questions = benchmark["questions"]

    # Filter by category or id
    if args.category:
        questions = [q for q in questions if q["category"] == args.category]
        if not questions:
            print(f"[ERROR] No questions in category: {args.category}")
            sys.exit(1)
    if args.id:
        questions = [q for q in questions if q["id"] == args.id]
        if not questions:
            print(f"[ERROR] No question with id: {args.id}")
            sys.exit(1)

    print(f"Running {len(questions)} questions for account: {account_id}")

    # Ensure schema uploaded
    if not ensure_schema_uploaded(account_id):
        sys.exit(1)

    # Run benchmark
    results = []
    start_time = time.time()

    for i, q in enumerate(questions, 1):
        status_char = "..."
        print(f"  [{i}/{len(questions)}] {q['id']}: {q['question'][:55]}", end="", flush=True)
        result = run_question(q, account_id)
        status_char = {
            "pass": "PASS", "fail": "FAIL", "skipped": "SKIP", "error": "ERR",
        }.get(result["status"], "???")
        latency = result["generation_latency_ms"]
        if result["execution_latency_ms"]:
            latency += result["execution_latency_ms"]
        print(f" — {status_char} ({latency}ms)")
        results.append(result)

    duration = time.time() - start_time

    # Print summary
    print(format_summary(results))

    # Save report
    report_path = save_report(results, account_id, duration)
    print(f"Report saved: {report_path}")

    # Print key metrics
    s_results = [r for r in results if r.get("sql_generated") and r.get("execution_latency_ms", 0) > 0]
    if s_results:
        first_att = _calc_exec_accuracy(results)
        post_rec = _calc_recovery_accuracy(results)
        print(f"\nFirst-attempt execution accuracy: {first_att}%")
        print(f"Post-recovery execution accuracy: {post_rec}%")
    print(f"Total duration: {int(duration)}s")


if __name__ == "__main__":
    main()
