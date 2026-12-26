"""Compare real Agent execution across source trees with the same offline fixtures.

Run from the repository root with PYTHONHASHSEED=0 and PYTHONPATH pointing to the
selected services/api/src. The fixed hash seed keeps the upstream set iteration
order stable; the script does not sort keywords, executed tools or report text.
Each scenario owns a new temporary database, including during a baseline comparison.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
from itertools import count
import json
import os
from pathlib import Path
import re
from unittest.mock import patch
from uuid import UUID

import test_agent_gap_loop as gap
import test_agent_report_recovery as recovery
import test_bounded_agent_contract as bounded
from scholarflow_api import database, full_text
from scholarflow_api.jobs.repository import get_job
from scholarflow_api.jobs.worker import DurableWorker, JobExecution
from scholarflow_api.schemas import AgentExecuteRequest
from scholarflow_api.services import agent_run_service as runs

SCENARIOS = (
    "completed", "no_hit", "invalid_action", "fallback", "local", "revision",
    "resume_revision", "resume_draft", "cancel", "repeat",
)


def fingerprint(value) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _snapshot(run_id):
    api = runs.get_agent_run_status(run_id)
    with database.get_connection() as db:
        row = dict(db.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone())
        events = db.execute("SELECT * FROM tool_events WHERE session_id=? ORDER BY rowid", (row["session_id"],))
        audits = db.execute("SELECT * FROM model_call_audits WHERE run_id=? ORDER BY rowid", (run_id,))
        revisions = db.execute("SELECT * FROM plan_revisions WHERE run_id=? ORDER BY rowid", (run_id,))
        artifacts = db.execute("SELECT * FROM artifacts WHERE project_id=? ORDER BY rowid", (row["project_id"],))
        return {
            "status": api.model_dump(mode="json"), "plan": json.loads(row.pop("plan_json")), "run": row,
            "events": list(map(dict, events)), "audits": list(map(dict, audits)),
            "revisions": list(map(dict, revisions)), "artifacts": list(map(dict, artifacts)),
            "job": asdict(get_job(run_id)),
        }


def _run_gap(name, fixture):
    if name == "no_hit":
        fixture.first = ""
    if name == "invalid_action":
        fixture.args = {"query": "EDSR Set5 x4 PSNR SSIM"}
    fixture.queue()
    run_id = fixture.run_id
    if name == "resume_revision":
        checkpoint = JobExecution.checkpoint

        def interrupt(execution, stage, progress, data):
            checkpoint(execution, stage, progress, data)
            if stage == "plan_revision":
                raise recovery.WorkerCrash()

        with patch.object(JobExecution, "checkpoint", interrupt), fixture.assertRaises(recovery.WorkerCrash):
            DurableWorker("first").run_once()
        with database.get_connection() as db:
            db.execute("UPDATE jobs SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (run_id,))
    fixture.assertTrue(DurableWorker("next").run_once())
    actual = _snapshot(run_id)
    if name == "invalid_action":
        fixture.assertFalse(fixture.calls)
        fixture.assertIn("rejected", actual["status"]["stop_reason"])
        fixture.assertIsNone(actual["status"]["artifact"])
    elif name == "no_hit":
        fixture.assertEqual(actual["status"]["summary_metrics"]["evidence_status"], "no_reliable_hit")
        fixture.assertEqual(actual["status"]["status"], "partial")
    else:
        fixture.assertEqual(fixture.calls, [gap.FULL, gap.FOCUS])
        fixture.assertTrue(actual["status"]["plan_revisions"][0]["executed"])
        fixture.assertEqual(actual["status"]["report_status"], "final")
    return dict(actual, queries=fixture.calls, observations=fixture.provider.observations)


def _run_recovery(name, fixture):
    run_id = fixture.queue()
    if name == "cancel":
        fixture.interrupt(run_id, "update_timeline", runs.cancel_agent_run)
        fixture.assert_unpublished(run_id)
        fixture.assertEqual(get_job(run_id).status, "cancelled")
        return _snapshot(run_id)
    fixture.interrupt(run_id, "save_artifact")
    fixture.assert_unpublished(run_id)
    interrupted = _snapshot(run_id)
    final = fixture.finish(run_id)
    fixture.assertEqual(final.result_artifact_id, interrupted["plan"]["tool_outputs"]["save_artifact"]["artifact_id"])
    fixture.search.assert_called_once()
    return dict(_snapshot(run_id), interrupted=interrupted, observations=fixture.provider.observations)


def _run_graph(name, fixture):
    if name in {"completed", "repeat"}:
        status, plan, _ = fixture._run_production(
            "literature_search", "direction_review", "save_artifact", "update_timeline", focused=True, papers=10,
        )
        fixture.assertEqual(status.status, "completed")
    else:
        actions = ("literature_search", "fallback") if name == "fallback" else ()
        status, plan, _ = fixture._run_production(*actions)
        fixture.assertEqual(status.execution_mode, "deterministic_tool_graph")
        fixture.assertEqual(status.status, "partial")
    fixture._assert_report(status, plan)
    result = _snapshot(status.run_id)
    if name == "repeat":
        replay = runs.execute_agent_run(status.run_id, AgentExecuteRequest(confirmed=True))
        fixture.assertEqual(result, _snapshot(status.run_id))
        result["replay"] = replay.model_dump(mode="json")
    return result


def _check_relations(fixture, result):
    """Validate order and reference integrity before normalizing clock values."""
    status, plan, row = result["status"], result["plan"], result["run"]
    fixture.assertEqual((status["run_id"], result["job"]["id"]), (row["id"], row["id"]))
    fixture.assertEqual(status["status"], row["status"])
    events = result["events"]
    trace = plan["bounded_agent"]["trace"]
    for items, field in ((events, "created_at"), (trace, "recorded_at")):
        times = [item[field] for item in items]
        fixture.assertEqual(times, sorted(times))
    fixture.assertEqual([step["index"] for step in trace], list(range(1, len(trace) + 1)))
    steps = {step["id"]: step["tool"] for step in status["steps"]}
    for item in trace:
        if item["step_id"]:
            fixture.assertEqual(steps[item["step_id"]], item["selected_tool"])
    for revision in result["revisions"]:
        source = next(event for event in events if event["id"] == revision["source_tool_result_id"])
        fixture.assertLessEqual(source["created_at"], revision["created_at"])
        fixture.assertEqual(revision["run_id"], row["id"])
    artifacts = {artifact["id"]: artifact for artifact in result["artifacts"]}
    for ref in status["artifact_refs"]:
        fixture.assertIn(ref["id"], artifacts)
        fixture.assertNotEqual(ref["id"], row["result_artifact_id"])
    fixture.assertEqual(status["result_artifact_id"], row["result_artifact_id"])
    if status["report_status"] == "final":
        report = artifacts[row["result_artifact_id"]]
        if budget := status.get("budget_usage"):
            seconds = plan["bounded_agent"]["runtime_seconds_used"]
            fixture.assertEqual(budget["runtime_seconds_used"], seconds)
            fixture.assertIn(f"用时 {seconds} / {budget['max_runtime_seconds']} 秒", report["content_markdown"])
        fixture.assertEqual(report["content_markdown"], status["artifact"]["content_markdown"])
        fixture.assertEqual(json.loads(report["content_json"])["plan"], plan)
    else:
        fixture.assertIsNone(status["artifact"])


def capture(name: str) -> dict:
    if name in {"completed", "repeat", "fallback", "local"}:
        fixture, run = bounded.BoundedAgentContractTest(), _run_graph
    elif name in {"cancel", "resume_draft"}:
        fixture, run = recovery.AgentReportRecoveryTest(), _run_recovery
    elif name in SCENARIOS:
        fixture, run = gap.GapLoopTest(), _run_gap
    else:
        raise ValueError(name)
    # Seed just the random UUID component, not business IDs. References,
    # idempotency keys and the sequence of allocations must still match.
    ids = count(1)
    # full_text reads the environment at import time, before fixture setup.
    with patch.object(full_text, "PDF_AUTO_FETCH_ENABLED", False), \
            patch.object(database, "uuid4", lambda: UUID(int=next(ids) << 64)), patch.dict(os.environ, {
        "SCHOLARFLOW_AGENT_MAX_RUNTIME_SECONDS": "120", "SCHOLARFLOW_AUTO_FETCH_PDF": "0",
        "SCHOLARFLOW_MODEL_PROVIDER": "local", "SCHOLARFLOW_RAG_GENERATION_PROVIDER": "local",
        "SCHOLARFLOW_RAG_EMBEDDING_PROVIDER": "local", "SCHOLARFLOW_ALLOW_ABSTRACT_TRANSFER": "0",
        "SCHOLARFLOW_ABSTRACT_TRANSLATION": "0", "OPENROUTER_API_KEY": "", "DEEPSEEK_API_KEY": "",
    }):
        try:
            fixture.setUp()
            result = run(name, fixture)
            _check_relations(fixture, result)
        finally:
            fixture.tearDown()
            fixture.doCleanups()
    return _normalize_time(result)


def _normalize_time(value):
    if isinstance(value, dict):
        return {key: ("<seconds>" if key in {"runtime_seconds", "runtime_seconds_used"} and isinstance(item, float)
                      else _normalize_time(item)) for key, item in value.items()}
    if isinstance(value, list):
        return list(map(_normalize_time, value))
    if isinstance(value, str):
        if value.startswith(("{", "[")):
            try:
                decoded = json.loads(value)
            except ValueError:
                pass
            else:
                return json.dumps(_normalize_time(decoded), ensure_ascii=False, sort_keys=True)
        # The measured duration now appears in the report too. Keep its limit and all counters.
        value = re.sub(r"(?<= · 用时 )\d+(?:\.\d+)?(?= / \d+ 秒)", "<seconds>", value)
        return re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:\+00:00|Z)", "<timestamp>", value)
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    if os.environ.get("PYTHONHASHSEED") != "0":
        parser.error("Set PYTHONHASHSEED=0 before running the trace command.")
    if Path("/private/tmp") not in args.output.resolve().parents:
        parser.error("Use a new output file under /private/tmp.")
    data = {name: capture(name) for name in SCENARIOS}
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, sort_keys=True, indent=2)
    for name, row in data.items():
        state = row["plan"]["bounded_agent"]
        print(name, row["status"]["status"], state["steps_executed"], state["model_calls"],
              len(row["revisions"]), fingerprint(row))
    if args.compare:
        other = json.loads(args.compare.read_text(encoding="utf-8"))
        if fingerprint(data) != fingerprint(other):
            changed = [key for key in sorted(data.keys() | other.keys()) if data.get(key) != other.get(key)]
            raise SystemExit("Agent behavior changed: " + ", ".join(changed))
        print(f"{len(data)} matching scenarios")


if __name__ == "__main__":
    main()
