"""Durable Agent report recovery on real SQLite, tools, job leases and checkpoints."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from scholarflow_api.agent_core import AgentActionDecision
from scholarflow_api.database import get_connection, init_db
from scholarflow_api.jobs.repository import get_job, lease_next_job
from scholarflow_api.jobs.worker import DurableWorker, JobExecution
from scholarflow_api.literature import LiteratureSearchResult, PaperCandidate
from scholarflow_api.schemas import AgentExecuteRequest, AgentPlanRequest, ProjectCreate
from scholarflow_api.services import agent_run_service as runs, agent_tool_service as tools
from scholarflow_api.services.agent_plan_service import create_agent_plan
from scholarflow_api.services.workflow_runtime import create_project
from test_bounded_agent_contract import ScriptedProvider


class WorkerCrash(BaseException):
    """Bypass the worker's recoverable error handler, as on process death."""


class AgentReportRecoveryTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "SCHOLARFLOW_DB_PATH": str(Path(directory) / "jobs.sqlite"),
            "SCHOLARFLOW_MODEL_PROVIDER": "local",
            "SCHOLARFLOW_AGENT_MAX_MODEL_CALLS": "8",
            "SCHOLARFLOW_AGENT_MAX_STEPS": "8",
            "SCHOLARFLOW_AGENT_MAX_RUNTIME_SECONDS": "120",
            "SCHOLARFLOW_AGENT_MAX_REPLANS": "2",
        }))
        init_db()
        self.project = create_project(ProjectCreate(title="Recovery", keyword="evidence retrieval"))
        self.search = self.enterContext(patch.object(
            tools, "search_literature", return_value=LiteratureSearchResult("retrieval", [], [], []),
        ))
        self.enterContext(patch(
            "scholarflow_api.direction_review.search_literature",
            return_value=LiteratureSearchResult("retrieval", [], [], []),
        ))
        self.observations = []
        self.provider = ScriptedProvider(self.choose)
        self.enterContext(patch.object(runs, "get_model_provider", return_value=self.provider))

    def choose(self, observation, allowed, budgets):
        last = observation["last_tool_result"]
        previous = last.get("tool")
        self.observations.append((
            previous, last.get("status"), tuple(observation["completed_or_attempted_tools"]),
            observation["artifact_created"], tuple(item["name"] for item in allowed),
            observation["paper_count"], budgets["steps"], budgets["model_calls"],
        ))
        if last.get("status") == "retryable_error":
            return AgentActionDecision("tool", "research_memory_query", reasoning_summary="use local evidence")
        tool = {
            None: "literature_search", "literature_search": "save_artifact",
            "research_memory_query": "save_artifact", "save_artifact": "update_timeline",
        }.get(previous)
        if not tool:
            return AgentActionDecision("finish", reasoning_summary="stop")
        return AgentActionDecision("tool", tool, reasoning_summary="record available evidence")

    def queue(self, *, local=False):
        self.observations = []
        self.search.reset_mock()
        response = create_agent_plan(
            AgentPlanRequest(project_id=self.project.id, task="Find evidence for retrieval."),
            provider_override=None if local else self.provider,
        )
        runs.execute_agent_run(response.run_id, AgentExecuteRequest(confirmed=True))
        with get_connection() as db:
            self.before_tools = db.execute("SELECT max(rowid) FROM tool_events").fetchone()[0]
        return response.run_id

    def stored(self, run_id):
        with get_connection() as db:
            row = db.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
            return dict(row), json.loads(row["plan_json"])

    def artifact(self, artifact_id):
        with get_connection() as db:
            return dict(db.execute("SELECT * FROM artifacts WHERE id=?", (artifact_id,)).fetchone())

    def expire(self, run_id):
        with get_connection() as db:
            db.execute("UPDATE jobs SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (run_id,))

    def interrupt(self, run_id, after, action=None):
        # Preserve the real persisted checkpoint, then inject a failure only
        # *after* the tool observation has been committed, not before the tool.
        checkpoint_job = JobExecution.checkpoint
        fired = []

        def checkpoint(execution, stage, progress, checkpoint):
            checkpoint_job(execution, stage, progress, checkpoint)
            plan = checkpoint["plan"]
            observed = plan["bounded_agent"]["last_observation"].get("tool") == after
            if plan["execution_mode"] == "deterministic_tool_graph":
                observed = any(s["tool"] == after and s["status"] == "done" for s in plan["steps"])
            if stage == after and observed and not fired:
                fired.append(stage)
                if action is None:
                    raise WorkerCrash()
                action(run_id)

        worker = DurableWorker("first", retry_backoff_seconds=0)
        with patch.object(JobExecution, "checkpoint", checkpoint):
            if action is None:
                with self.assertRaises(WorkerCrash):
                    worker.run_once()
                self.assertEqual(get_job(run_id).status, "running")
                self.expire(run_id)
            else:
                self.assertTrue(worker.run_once())
        self.assertEqual(fired, [after])

    def assert_unpublished(self, run_id):
        row, _ = self.stored(run_id)
        self.assertIsNone(row["result_artifact_id"])
        status = runs.get_agent_run_status(run_id)
        self.assertIsNone(status.result_artifact_id)
        self.assertIsNone(status.artifact)
        self.assertNotEqual(status.report_status, "final")
        with get_connection() as db:
            self.assertFalse(db.execute(
                "SELECT 1 FROM tool_events WHERE session_id=? AND tool='bounded_agent.complete' AND rowid>?",
                (row["session_id"], self.before_tools),
            ).fetchone())

    def test_worker_loads_legacy_local_plan_without_execution_metadata(self):
        run_id = self.queue(local=True)
        _, plan = self.stored(run_id)
        for key in ("bounded_agent", "execution_mode", "report_status"):
            plan.pop(key, None)
        with get_connection() as connection:
            connection.execute("UPDATE agent_runs SET plan_json=? WHERE id=?", (json.dumps(plan), run_id))
        self.finish(run_id)
        self.search.assert_called_once()
        self.assertEqual(self.stored(run_id)[1]["execution_mode"], "deterministic_tool_graph")

    def test_malformed_revision_uses_audited_deterministic_policy_once(self):
        def choose(observation, allowed, budgets):
            if not observation["last_tool_result"].get("tool"):
                return AgentActionDecision("tool", "literature_search", replan=True)
            return self.choose(observation, allowed, budgets)

        self.provider.chooser = choose
        self.provider.propose_plan_revision = lambda *args: {"invalid": True}
        run_id = self.queue()
        self.finish(run_id)
        self.search.assert_called_once()
        with get_connection() as db:
            rows = db.execute("SELECT deterministic_fallback_reason FROM plan_revisions WHERE run_id=?", (run_id,))
            self.assertEqual([row[0] for row in rows], ["invalid_plan_revision_candidate"])

    def test_resume_after_model_requested_revision_keeps_the_selected_action(self):
        def choose(observation, allowed, budgets):
            if not observation["last_tool_result"].get("tool"):
                return AgentActionDecision("tool", "literature_search", replan=True)
            return self.choose(observation, allowed, budgets)

        self.provider.chooser = choose
        checkpoint = JobExecution.checkpoint
        with patch.dict(os.environ, {"SCHOLARFLOW_AGENT_MAX_REPLANS": "1"}):
            for interrupt in (False, True):
                run_id = self.queue()
                if interrupt:
                    def crash(execution, stage, progress, payload):
                        checkpoint(execution, stage, progress, payload)
                        if stage == "plan_revision":
                            raise WorkerCrash()

                    with patch.object(JobExecution, "checkpoint", crash), self.assertRaises(WorkerCrash):
                        DurableWorker("first").run_once()
                    self.expire(run_id)
                self.assertTrue(DurableWorker("resume").run_once())
                row, plan = self.stored(run_id)
                state = plan["bounded_agent"]
                self.assertEqual((state["model_calls"], state["plan_revision_count"],
                                  state["steps_executed"], self.search.call_count), (3, 1, 3, 1))
                self.assertTrue(row["result_artifact_id"])
                self.assertEqual(state["trace"][0]["step_id"],
                                 next(s["id"] for s in plan["steps"] if s["tool"] == "literature_search"))
                self.assertNotIn("pending_step_id", state)

    def finish(self, run_id):
        self.assertTrue(DurableWorker("next", retry_backoff_seconds=0).run_once())
        job = get_job(run_id)
        self.assertEqual(job.status, "completed", job.error)
        row, plan = self.stored(run_id)
        status = runs.get_agent_run_status(run_id)
        self.assertEqual(job.result["status"], status.status)
        self.assertEqual(job.result["artifact_id"], status.result_artifact_id)
        self.assertEqual(status.status, "partial")
        self.assertEqual(status.report_status, "final")
        self.assertEqual(row["result_artifact_id"], status.result_artifact_id)
        self.assertEqual(status.artifact.id, status.result_artifact_id)
        self.assertEqual(status.artifact.id, plan["tool_outputs"]["save_artifact"]["artifact_id"])
        self.assertNotIn(status.artifact.id, [ref.id for ref in status.artifact_refs])
        report = json.loads(status.artifact.content_json)
        self.assertEqual(report["artifact_role"], "final_report")
        self.assertEqual((report["run_id"], report["project_id"]), (run_id, row["project_id"]))
        self.assertEqual(report["status"], status.status)
        self.assertEqual(report["run_status_summary"], status.run_status_summary)
        self.assertEqual(report["plan"], plan)
        self.assertEqual(report["tool_outputs"], plan["tool_outputs"])
        self.assertEqual(report["workflow_steps"], [step.model_dump() for step in status.workflow_steps])
        self.assertEqual(report["summary_metrics"], status.summary_metrics)
        self.assertEqual(report["artifact_refs"], [ref.model_dump() for ref in status.artifact_refs])
        self.assertIn("Status: partial", status.artifact.content_markdown)
        self.assertEqual(report["bounded_agent"]["trace"], plan["bounded_agent"]["trace"])
        self.assertNotIn("search_mock_papers", plan["tool_outputs"])
        with get_connection() as db:
            reports = db.execute(
                "SELECT id FROM artifacts WHERE project_id=? AND json_valid(content_json) "
                "AND json_extract(content_json, '$.run_id')=? "
                "AND json_extract(content_json, '$.artifact_role') IN ('report_draft','final_report')",
                (row["project_id"], run_id),
            ).fetchall()
        self.assertEqual([item["id"] for item in reports], [status.result_artifact_id])
        return status

    def projection(self, after=None):
        run_id = self.queue()
        if after:
            self.interrupt(run_id, after)
            self.assert_unpublished(run_id)
            checkpoint_plan = get_job(run_id).checkpoint["plan"]
            self.assertNotIn("search_mock_papers", checkpoint_plan["tool_outputs"])
            if after != "literature_search":
                draft_id = checkpoint_plan["tool_outputs"]["save_artifact"]["artifact_id"]
                draft = json.loads(self.artifact(draft_id)["content_json"])
                self.assertEqual(draft["artifact_role"], "report_draft")
                self.assertEqual((draft["project_id"], draft["run_id"]), (self.project.id, run_id))
                self.assertEqual(runs.get_agent_run_status(run_id).report_status, "draft")
        status = self.finish(run_id)
        self.search.assert_called_once()
        self.assertEqual(len(self.observations), 3)
        self.assertFalse(self.observations[1][3])
        self.assertNotIn("update_timeline", self.observations[1][4])
        self.assertEqual(set(self.observations[2][2]), {"literature_search", "save_artifact"})
        self.assertIn("update_timeline", self.observations[2][4])
        self.assertEqual(len(status.artifact_refs), 1)
        paper_table, = status.workflow_steps
        self.assertEqual(paper_table.artifact_refs, status.artifact_refs)
        self.assertEqual(paper_table.status, "partial" if status.paper_count else "blocked")
        self.assertEqual(status.summary_metrics["evidence_status"], "no_reliable_hit")
        return (
            self.observations, status.status, status.run_status_summary,
            [(s.tool, s.status) for s in status.steps], status.paper_count,
            [(w.step_id, w.status, w.summary, len(w.artifact_refs)) for w in status.workflow_steps],
            [(e["result"].get("tool"), e["result"]["status"])
             for e in json.loads(status.artifact.content_json)["bounded_agent"]["trace"]],
        )

    def test_replay_preserves_eligibility_observations_and_evidence(self):
        for papers in ([], [PaperCandidate(
            title="Offline comparison", year="2026", authors="Fixture", abstract="We study retrieval.",
            type="Method", venue="Tests", source="arxiv", url="", relation="", priority="High",
        )]):
            self.search.return_value = LiteratureSearchResult("retrieval", [], papers, [])
            reference = self.projection()
            self.assertEqual(reference[4], len(papers))
            for after in ("literature_search", "save_artifact", "update_timeline"):
                with self.subTest(after=after, papers=len(papers)):
                    self.assertEqual(self.projection(after), reference)

    def test_resume_keeps_retryable_failure_and_uses_real_memory_tool(self):
        run_id = self.queue()
        self.search.side_effect = TimeoutError("retrieval interrupted")
        self.interrupt(run_id, "literature_search")
        status = self.finish(run_id)
        self.search.assert_called_once()
        self.assertEqual(self.observations[1][1:3], ("retryable_error", ("literature_search",)))
        outputs = json.loads(status.artifact.content_json)["tool_outputs"]
        self.assertIn("retrieval interrupted", outputs["literature_search"]["errors"])
        self.assertIn("research_memory_query", outputs)

    def test_fatal_failure_checkpoint_stops_without_requesting_another_action(self):
        run_id = self.queue()
        self.search.side_effect = ValueError("invalid input at search boundary")
        self.interrupt(run_id, "literature_search")
        self.assertTrue(DurableWorker("next").run_once())
        self.search.assert_called_once()
        self.assertEqual(len(self.observations), 1)
        self.assert_unpublished(run_id)
        _, plan = self.stored(run_id)
        self.assertIn("fatal", plan["bounded_agent"]["stop_reason"])
        self.assertEqual(plan["tool_outputs"]["literature_search"]["tool_result_status"], "fatal_error")
        self.assertEqual(runs.get_agent_run_status(run_id).status, "partial")

    def test_deterministic_and_fallback_resume_their_own_draft(self):
        def fallback(observation, allowed, budgets):
            if not observation["last_tool_result"].get("tool"):
                return self.choose(observation, allowed, budgets)
            return AgentActionDecision("fallback", reasoning_summary="continue on local graph")

        self.provider.chooser = fallback
        for local in (True, False):
            with self.subTest(local=local):
                run_id = self.queue(local=local)
                self.interrupt(run_id, "save_artifact")
                self.assert_unpublished(run_id)
                _, plan = self.stored(run_id)
                self.assertEqual(plan["execution_mode"], "deterministic_tool_graph")
                draft_id = plan["tool_outputs"]["save_artifact"]["artifact_id"]
                status = self.finish(run_id)
                self.assertEqual(status.result_artifact_id, draft_id)
                self.search.assert_called_once()
                with get_connection() as db:
                    saved = db.execute(
                        "SELECT count(*) FROM tool_events WHERE rowid>? AND tool='save_artifact' AND status='done'",
                        (self.before_tools,),
                    ).fetchone()[0]
                self.assertEqual(saved, 1)
                outputs = json.loads(status.artifact.content_json)["tool_outputs"]
                self.assertEqual(outputs["research_decision"]["experiment_status"], "blocked")
                self.assertEqual(outputs["research_memory_query"]["answer_status"], "blocked")

    def test_cancel_before_publication(self):
        run_id = self.queue()
        self.interrupt(run_id, "update_timeline", runs.cancel_agent_run)
        self.assertEqual(get_job(run_id).status, "cancelled")
        self.assertEqual(runs.get_agent_run_status(run_id).status, "cancelled")
        self.assert_unpublished(run_id)

    def test_cancellation_survives_lost_lease_before_worker_ack(self):
        run_id = self.queue()
        with patch("scholarflow_api.jobs.worker.mark_job_cancelled", side_effect=runs.LeaseLost):
            self.interrupt(run_id, "save_artifact", runs.cancel_agent_run)
        self.expire(run_id)
        self.assertTrue(DurableWorker("next").run_once())
        self.assertEqual(get_job(run_id).status, "cancelled")
        self.assertEqual(runs.get_agent_run_status(run_id).status, "cancelled")
        self.assert_unpublished(run_id)
        self.search.assert_called_once()

    def test_runtime_expiration_at_publication_is_not_a_success(self):
        run_id = self.queue()
        with patch.object(runs, "time") as clock:
            clock.monotonic.return_value = 0

            def timeout(_run_id):
                clock.monotonic.return_value = 1000

            self.interrupt(run_id, "update_timeline", timeout)
        _, plan = self.stored(run_id)
        status = runs.get_agent_run_status(run_id)
        self.assertIn(status.status, {"partial", "failed"})
        self.assertIn("max_runtime_seconds", plan["bounded_agent"].get("stop_reason", "") + status.run_status_summary)
        self.assertEqual(len(self.observations), 3)
        if status.artifact is not None:
            self.assertEqual(json.loads(status.artifact.content_json)["status"], status.status)
            self.assertIn("max_runtime_seconds", status.artifact.content_markdown)

    def test_lease_expiration_alone_prevents_publication(self):
        run_id = self.queue()
        self.interrupt(run_id, "update_timeline", self.expire)
        self.assertEqual(get_job(run_id).status, "running")
        self.assertEqual(runs.get_agent_run_status(run_id).status, "running")
        self.assert_unpublished(run_id)
        self.finish(run_id)

    def test_finish_returning_after_deadline_cannot_publish(self):
        run_id = self.queue()
        with patch.object(runs, "time") as clock:
            clock.monotonic.return_value = 0

            def slow_finish(observation, allowed, budgets):
                if observation["artifact_created"]:
                    clock.monotonic.return_value = 121
                    return AgentActionDecision("finish", reasoning_summary="late")
                return self.choose(observation, allowed, budgets)

            self.provider.chooser = slow_finish
            DurableWorker("slow").run_once()
        status = runs.get_agent_run_status(run_id)
        self.assertEqual(status.status, "partial")
        self.assertIn("max_runtime_seconds", status.run_status_summary)
        self.assertEqual(status.report_status, "draft")
        self.assert_unpublished(run_id)

    def test_worker_of_different_session_cannot_commit_intent(self):
        run_id = self.queue()
        job = lease_next_job("owner")
        with get_connection() as db:
            db.execute("UPDATE jobs SET session_id=NULL WHERE id=?", (run_id,))
        with self.assertRaises(runs.LeaseLost):
            runs.run_agent_job(job, JobExecution(run_id, "owner"))
        self.search.assert_not_called()
        self.assert_unpublished(run_id)

    def test_stale_callback_cannot_close_an_active_lease(self):
        run_id = self.queue()
        job = lease_next_job("owner")
        self.assertEqual(job.id, run_id)
        before = self.stored(run_id)
        runs.persist_agent_job_failure(replace(job, status="failed"), RuntimeError("obsolete"))
        runs.persist_agent_job_cancellation(replace(job, status="cancelled"))
        self.assertEqual(self.stored(run_id), before)
        self.expire(run_id)
        self.finish(run_id)
        self.search.assert_called_once()

    def test_late_worker_callbacks_cannot_replace_committed_report(self):
        run_id = self.queue()
        self.finish(run_id)
        row, _ = self.stored(run_id)
        job = get_job(run_id)
        runs.persist_agent_job_failure(job, RuntimeError("late failure"))
        runs.persist_agent_job_cancellation(job)
        self.assertEqual(self.stored(run_id)[0], row)
        self.assertEqual(runs.get_agent_run_status(run_id).report_status, "final")

    def test_inconsistent_report_snapshot_is_unknown_and_not_rewritten(self):
        run_id = self.queue()
        status = self.finish(run_id)
        payload = json.loads(status.artifact.content_json)
        payload["plan"]["steps"][1]["status"] = "done"
        stale = json.dumps(payload)
        with get_connection() as db:
            db.execute("UPDATE artifacts SET content_json=? WHERE id=?", (stale, status.artifact.id))
        restored = runs.get_agent_run_status(run_id)
        self.assertEqual(restored.report_status, "unknown")
        self.assertIsNone(restored.artifact)
        self.assertEqual(self.artifact(status.artifact.id)["content_json"], stale)
        self.assertEqual(len(self.observations), 3)
        self.search.assert_called_once()

    def test_replaced_worker_cannot_publish(self):
        def transfer(run_id):
            self.expire(run_id)
            lease_next_job("replacement")

        run_id = self.queue()
        self.interrupt(run_id, "update_timeline", transfer)
        self.assertEqual(get_job(run_id).lease_owner, "replacement")
        self.assertEqual(runs.get_agent_run_status(run_id).status, "running")
        self.assert_unpublished(run_id)
        self.expire(run_id)
        self.finish(run_id)
        self.assertEqual(len(self.observations), 3)
        self.search.assert_called_once()

    def test_failed_publication_rolls_back_binding_and_is_retried_once(self):
        run_id = self.queue()
        with get_connection() as db:
            db.execute("""
                CREATE TRIGGER fail_publication AFTER UPDATE OF content_json ON artifacts
                WHEN json_extract(NEW.content_json, '$.artifact_role') = 'final_report'
                BEGIN SELECT RAISE(ABORT, 'injected terminal write failure'); END
            """)
        self.assertTrue(DurableWorker("first", retry_backoff_seconds=0).run_once())
        job = get_job(run_id)
        self.assertEqual(job.status, "retry_wait", job.error)
        self.assertIn("injected terminal write failure", job.error)
        self.assert_unpublished(run_id)
        _, plan = self.stored(run_id)
        self.assertEqual(plan["report_status"], "draft")
        draft_id = plan["tool_outputs"]["save_artifact"]["artifact_id"]
        draft = json.loads(self.artifact(draft_id)["content_json"])
        self.assertEqual(draft["artifact_role"], "report_draft")
        with get_connection() as db:
            db.execute("DROP TRIGGER fail_publication")
        status = self.finish(run_id)
        self.assertEqual(status.result_artifact_id, draft_id)
        self.assertEqual(len(self.observations), 3)
        self.search.assert_called_once()

    def test_replay_after_commit_before_job_ack_never_executes_or_rewrites(self):
        run_id = self.queue()
        with patch("scholarflow_api.jobs.worker.complete_job", side_effect=WorkerCrash):
            with self.assertRaises(WorkerCrash):
                DurableWorker("first").run_once()
        row, _ = self.stored(run_id)
        report = self.artifact(row["result_artifact_id"])
        self.expire(run_id)
        self.finish(run_id)
        self.assertEqual(len(self.observations), 3)
        self.assertEqual(self.artifact(row["result_artifact_id"]), report)
        self.assertEqual(self.stored(run_id)[0], row)
        self.search.assert_called_once()

    def test_other_runs_checkpoint_cannot_skip_search_or_adopt_its_draft(self):
        previous = self.queue()
        self.interrupt(previous, "save_artifact")
        checkpoint = get_job(previous).checkpoint
        self.finish(previous)
        current = self.queue()
        with get_connection() as db:
            db.execute("UPDATE jobs SET checkpoint_json=? WHERE id=?", (json.dumps(checkpoint), current))
        status = self.finish(current)
        self.search.assert_called_once()
        self.assertEqual(self.observations[0][2], ())
        self.assertEqual(json.loads(status.artifact.content_json)["plan"]["run_id"], current)

    def test_unbound_checkpoint_cannot_override_current_run(self):
        previous = self.queue()
        self.interrupt(previous, "literature_search")
        checkpoint = get_job(previous).checkpoint
        self.finish(previous)
        del checkpoint["plan"]["run_id"]
        current = self.queue()
        with get_connection() as db:
            db.execute("UPDATE jobs SET checkpoint_json=? WHERE id=?", (json.dumps(checkpoint), current))
        self.finish(current)
        self.search.assert_called_once()
        self.assertEqual(self.observations[0][2], ())

    def test_foreign_report_id_in_restored_output_is_never_trusted(self):
        previous = self.queue()
        self.interrupt(previous, "save_artifact")
        foreign_id = self.stored(previous)[1]["tool_outputs"]["save_artifact"]["artifact_id"]
        # Simulate a concurrent owner keeping its lease: the next worker must
        # lease the new run, not recover the owner of the unrelated draft.
        with get_connection() as db:
            db.execute("UPDATE jobs SET lease_until='2100-01-01T00:00:00+00:00' WHERE id=?", (previous,))
        original = self.artifact(foreign_id)
        self.assertEqual(json.loads(original["content_json"])["artifact_role"], "report_draft")
        run_id = self.queue()
        self.interrupt(run_id, "save_artifact")
        _, plan = self.stored(run_id)
        own_id = plan["tool_outputs"]["save_artifact"]["artifact_id"]
        checkpoint = get_job(run_id).checkpoint
        # Corrupt both sources with a genuine draft ID from another
        # run of the very same project. Only the artifact binding is reliable.
        for value in (plan, checkpoint["plan"]):
            value["tool_outputs"]["save_artifact"]["artifact_id"] = foreign_id
            value["artifact_refs"].append({k: original[k] for k in ("id", "title", "kind", "created_at")})
            for step in value["steps"]:
                if step["tool"] == "save_artifact":
                    step["metrics"]["artifact_id"] = foreign_id
        with get_connection() as db:
            db.execute("UPDATE agent_runs SET plan_json=? WHERE id=?", (json.dumps(plan), run_id))
            db.execute("UPDATE jobs SET checkpoint_json=? WHERE id=?", (json.dumps(checkpoint), run_id))
        self.assertNotIn(foreign_id, [r.id for r in runs.get_agent_run_status(run_id).artifact_refs])
        self.assertTrue(DurableWorker("next").run_once())
        status = runs.get_agent_run_status(run_id)
        self.assertEqual(self.artifact(foreign_id), original)
        self.assertIn(status.result_artifact_id, {None, own_id})
        self.assertNotEqual(self.stored(run_id)[0]["result_artifact_id"], foreign_id)
        self.assertNotIn("update_timeline", [s.tool for s in status.steps if s.status == "done"])
        self.assertNotIn(foreign_id, [ref.id for ref in status.artifact_refs])
        self.assertNotIn(status.status, {"completed", "completed_with_warnings"})
        self.search.assert_called_once()
