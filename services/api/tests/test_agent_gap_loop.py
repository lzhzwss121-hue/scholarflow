"""Production loop + SQLite. Only the model and HTTP response boundary are scripted."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from scholarflow_api import literature
from scholarflow_api.agent_core import AgentActionDecision, validate_agent_action_json
from scholarflow_api.database import get_connection, init_db, utc_now
from scholarflow_api.schemas import AgentExecuteRequest, AgentPlanRequest, ProjectCreate
from scholarflow_api.services import agent_run_service as runs, agent_tool_service as tools
from scholarflow_api.services.agent_plan_service import create_agent_plan
from scholarflow_api.services.workflow_runtime import create_project
from test_bounded_agent_contract import ScriptedProvider

TASK = "检索 SwinIR Set5 x4 PSNR SSIM，仅限 OpenAlex，排除 LPIPS"
FULL = "SwinIR Set5 x4 PSNR SSIM"
FOCUS = "SwinIR Set5 x4 SSIM"
SEARCH = "literature_search"


class GapLoopTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "SCHOLARFLOW_DB_PATH": str(Path(folder) / "loop.sqlite"),
            "SCHOLARFLOW_MODEL_PROVIDER": "local", "SCHOLARFLOW_ABSTRACT_TRANSLATION": "0",
            "SCHOLARFLOW_ALLOW_ABSTRACT_TRANSFER": "0", "SCHOLARFLOW_RAG_EMBEDDING_PROVIDER": "local",
            "SCHOLARFLOW_AGENT_MAX_STEPS": "8", "SCHOLARFLOW_AGENT_MAX_REPLANS": "2",
            "SCHOLARFLOW_AGENT_MAX_MODEL_CALLS": "8", "OPENALEX_EMAIL": "", "OPENALEX_API_KEY": "",
        }))
        init_db()
        self.project = create_project(ProjectCreate(title="Local private notes", keyword="evidence RAG"))
        self.enterContext(patch.object(literature, "RETRIEVAL_CACHE_TTL_SECONDS", 0))
        self.enterContext(patch.object(literature, "request_text", side_effect=self.remote))
        self.spy = self.enterContext(patch.object(tools, "search_literature", wraps=tools.search_literature))
        self.provider = ScriptedProvider(self.choose, plan_tools=(SEARCH, "save_artifact", "update_timeline"))
        self.enterContext(patch.object(runs, "get_model_provider", return_value=self.provider))
        self.calls = []
        self.first = "PSNR 32.4 dB"
        self.second = "SSIM 0.91"
        self.args = {"max_results": 3, "sources": ["openalex"], "query": FULL}
        self.follow = {"query": FOCUS}

    def remote(self, url):
        params = parse_qs(urlsplit(url).query)
        query = (params.get("search") or params["search_query"])[0]
        self.calls.append(query)
        result = self.second if "psnr" not in query.lower() else self.first
        sentence = "SwinIR on Set5 x4 reports " + result + "."
        return json.dumps({"results": [{
            "display_name": sentence, "publication_year": int(utc_now()[:4]),
            "id": "https://openalex.org/W" + ("1234" if result == self.first else "4567"),
            "abstract_inverted_index": {word: [i] for i, word in enumerate(sentence.split())},
        }] if result else []})

    def choose(self, observation, allowed, budgets):
        last = observation["last_tool_result"].get("tool")
        if not last:
            tool, args = SEARCH, self.args
        elif last == SEARCH and observation.get("suggested_search"):
            tool, args = SEARCH, self.follow
        else:
            tool = "update_timeline" if last == "save_artifact" else "save_artifact"
            args = {}
        return AgentActionDecision("tool", tool, arguments=args, reasoning_summary="act on observed gap")

    def queue(self):
        plan = create_agent_plan(AgentPlanRequest(project_id=self.project.id, task=TASK), provider_override=self.provider)
        self.run_id = plan.run_id
        runs.execute_agent_run(plan.run_id, AgentExecuteRequest(confirmed=True))

    def finish(self):
        runs.run_agent_loop(self.run_id)
        return runs.get_agent_run_status(self.run_id)

    def stored(self):
        with get_connection() as db:
            return json.loads(db.execute("SELECT plan_json FROM agent_runs WHERE id=?", (self.run_id,)).fetchone()[0])

    def test_covered_stops_without_supplement(self):
        self.first += " and SSIM 0.91"
        self.queue()
        status = self.finish()
        self.assertEqual(self.spy.call_count, 1)
        self.assertEqual(self.spy.call_args.args[0], FULL)
        self.assertEqual(status.search_history[0].missing, [])
        self.assertEqual(set(status.search_history[0].covered), {"PSNR", "SSIM"})
        self.assertEqual(status.plan_revisions, [])
        self.assertNotIn(SEARCH, self.provider.observations[1].get("eligible_tools", []))
        self.assertEqual(status.report_status, "final")

    def test_focus_gap_and_preserve_both_tables(self):
        self.queue()
        status = self.finish()
        self.assertEqual([call.args[0] for call in self.spy.call_args_list], [FULL, FOCUS])
        for call in self.spy.call_args_list:
            self.assertEqual(call.kwargs["max_results"], 3)
            self.assertEqual(call.kwargs["sources"], ["openalex"])
        self.assertEqual([row.gained for row in status.search_history], [["PSNR"], ["SSIM"]])
        self.assertEqual(status.search_history[-1].missing, [])
        self.assertEqual(len(status.artifact_refs), 2)
        self.assertEqual(len({step.id for step in status.steps if step.tool == SEARCH}), 2)
        self.assertEqual(len(status.papers), 2)
        self.assertTrue(status.plan_revisions[0].executed)
        self.assertEqual(status.report_status, "final")
        self.assertEqual(status.status, "partial")
        self.assertIn(FOCUS, status.artifact.content_markdown)
        self.assertNotIn("Local private notes", json.dumps(self.provider.observations))
        self.assertNotIn("reports PSNR", json.dumps(self.provider.observations))
        observation = self.provider.observations[1]
        self.assertEqual(observation["missing"], ["SSIM"])
        self.assertEqual(observation["covered"], ["PSNR"])
        self.assertEqual(observation["suggested_search"]["query"], FOCUS)
        self.assertIn("steps", observation["remaining_budgets"])
        self.assertIn("LPIPS", observation["constraints"]["excluded_concepts"])

    def test_reject_unsafe_arguments_without_any_tool_or_fallback(self):
        self.args = {"query": "EDSR Set5 x4 PSNR SSIM"}
        self.queue()
        status = self.finish()
        self.assertEqual(self.spy.call_count, 0)
        self.assertEqual(status.status, "partial")
        self.assertEqual(self.stored()["bounded_agent"]["steps_executed"], 0)

    def test_empty_followup_keeps_first_result_and_gap(self):
        self.second = ""
        self.queue()
        status = self.finish()
        self.assertEqual(self.calls, [FULL, FOCUS])
        last = status.search_history[-1]
        self.assertEqual((last.covered, last.missing, last.gained), (["PSNR"], ["SSIM"], []))
        self.assertEqual(last.work_count, 1)
        self.assertEqual(len(status.papers), 1)
        self.assertIn("停止补检", last.stop_reason)
        self.assertNotIn(SEARCH, self.provider.observations[2]["eligible_tools"])
        self.assertEqual(status.status, "partial")

    def test_no_result_never_repeats_the_primary_query(self):
        self.first = ""
        self.queue()
        status = self.finish()
        self.assertEqual(self.calls, [FULL])
        self.assertEqual(status.search_history[0].missing, ["PSNR", "SSIM"])
        self.assertEqual(status.search_history[0].gained, [])
        self.assertEqual(status.summary_metrics["evidence_status"], "no_reliable_hit")

    def test_conflict_remains_unanswered_after_a_new_value(self):
        self.second = "PSNR 30.7 dB and SSIM 0.91"
        self.queue()
        status = self.finish()
        self.assertEqual(self.calls, [FULL, FOCUS])
        last = status.search_history[-1]
        self.assertEqual((last.covered, last.missing, last.conflicts), (["SSIM"], ["PSNR"], ["PSNR"]))
        self.assertIn("冲突", last.stop_reason)
        self.assertEqual(status.status, "partial")
        facts = json.loads(status.artifact.content_json)["tool_outputs"][SEARCH]["search_facts"]
        self.assertEqual(facts["values"]["PSNR"], ["30.7db", "32.4db"])

    def test_reject_duplicate_expanded_or_unsafe_second_request(self):
        for params in ({"query": "ssim set5 x4 psnr swinir"}, {"query": "SwinIR Set5 x2 SSIM"},
                       {"sources": ["arxiv"]}, {"max_results": 4}, {"max_results": "2"},
                       {"query": "SwinIR Set5 x4 LPIPS"}, {"query": "file:///tmp/data"}):
            with self.subTest(params=params):
                self.calls.clear()
                self.follow = params
                self.queue()
                status = self.finish()
                self.assertEqual(self.calls, [FULL])
                self.assertEqual(status.search_history[0].missing, ["SSIM"])
                self.assertIn("rejected", status.stop_reason)
                self.assertEqual(len(status.plan_revisions), 0)

    def test_budget_zero_revisions_disables_supplement(self):
        with patch.dict(os.environ, {"SCHOLARFLOW_AGENT_MAX_REPLANS": "0"}):
            self.queue()
        status = self.finish()
        self.assertEqual(self.calls, [FULL])
        self.assertIn("预算", status.search_history[-1].stop_reason)
        self.assertEqual(status.search_history[-1].missing, ["SSIM"])

    def test_timeout_is_a_separate_retry_not_a_missing_metric(self):
        remote = self.remote
        attempts = []
        def timeout_once(url):
            attempts.append(url)
            if len(attempts) == 1:
                raise TimeoutError("private failure")
            return remote(url)
        self.provider.chooser = lambda o, a, b: (
            AgentActionDecision("tool", SEARCH, reasoning_summary="retry connection")
            if o["last_tool_result"]["retryable"] else self.choose(o, a, b)
        )
        self.first += " and SSIM 0.91"
        with patch.object(literature, "request_text", side_effect=timeout_once):
            self.queue()
            status = self.finish()
        self.assertEqual(len(attempts), 2)
        self.assertEqual([h.kind for h in status.search_history], ["initial", "retry"])
        self.assertEqual([h.max_results for h in status.search_history], [3, 3])
        self.assertEqual(status.search_history[-1].missing, [])
        self.assertNotIn("private failure", json.dumps(self.provider.observations))
        self.assertFalse(self.provider.observations[1]["suggested_search"])

    def test_restart_after_revision_or_committed_search_does_not_replay(self):
        from scholarflow_api.jobs.worker import DurableWorker, JobExecution

        class Crash(BaseException):
            pass

        for stage, count in (("plan_revision", 1), (SEARCH, 2)):
            with self.subTest(stage=stage):
                self.calls.clear()
                self.provider.observations.clear()
                self.queue()
                checkpoint = JobExecution.checkpoint
                def interrupt(execution, name, progress, data):
                    checkpoint(execution, name, progress, data)
                    history = data["bounded_agent"].get("search_history") or []
                    if name == stage and len(history) == count:
                        raise Crash()
                with patch.object(JobExecution, "checkpoint", interrupt), self.assertRaises(Crash):
                    DurableWorker("one").run_once()
                with get_connection() as db:
                    db.execute("UPDATE jobs SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (self.run_id,))
                self.assertTrue(DurableWorker("two").run_once())
                status = runs.get_agent_run_status(self.run_id)
                self.assertEqual(self.calls, [FULL, FOCUS])
                self.assertEqual(len(status.artifact_refs), 2)
                self.assertEqual(status.report_status, "final")
                self.assertTrue(status.plan_revisions[0].executed)
                state = self.stored()["bounded_agent"]
                self.assertEqual(state["plan_revision_count"], 1)
                self.assertEqual(state["steps_executed"], 4)
                self.assertEqual(state["model_calls"], 4)
                self.assertEqual(len(self.provider.observations), 4)
                self.assertEqual([h.gained for h in status.search_history], [["PSNR"], ["SSIM"]])

    def test_cancel_after_revision_does_not_dispatch(self):
        from scholarflow_api.jobs.worker import DurableWorker, JobExecution
        self.queue()
        checkpoint = JobExecution.checkpoint
        def cancel(execution, name, progress, data):
            checkpoint(execution, name, progress, data)
            if name == "plan_revision":
                runs.cancel_agent_run(self.run_id)
        with patch.object(JobExecution, "checkpoint", cancel):
            self.assertTrue(DurableWorker("cancel").run_once())
        status = runs.get_agent_run_status(self.run_id)
        self.assertEqual(status.status, "cancelled")
        self.assertEqual(self.calls, [FULL])
        self.assertEqual(status.stop_reason, "用户取消")
        self.assertEqual(status.search_history[0].missing, ["SSIM"])
        self.assertFalse(status.plan_revisions[0].executed)

    def test_zero_gain_even_on_a_returned_paper_stops(self):
        self.second = "SSIM measurements are unavailable"
        self.queue()
        status = self.finish()
        self.assertEqual(self.calls, [FULL, FOCUS])
        self.assertEqual(status.search_history[-1].gained, [])
        self.assertEqual(status.search_history[-1].missing, ["SSIM"])
        self.assertEqual(status.search_history[-1].work_count, 2)
        self.assertFalse(self.provider.observations[2]["suggested_search"])

    def test_invalid_provider_response_cannot_dispatch_even_on_fallback(self):
        from scholarflow_api.agent_core import fallback_agent_action
        self.queue()
        self.provider.choose_next_action = lambda *_: fallback_agent_action(
            requested_provider="scripted", requested_model="fixture",
            fallback_reason="invalid_response", response_status="invalid_response",
        )
        status = self.finish()
        self.assertEqual(status.status, "partial")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.stored()["bounded_agent"]["steps_executed"], 0)
        with get_connection() as db:
            count = db.execute("SELECT COUNT(*) FROM model_call_audits WHERE run_id=? AND purpose='choose_next_action'",
                               (self.run_id,)).fetchone()[0]
            self.assertEqual(count, 1)

    def test_local_worker_retry_has_new_id_but_no_model_actions(self):
        from scholarflow_api.jobs.worker import DurableWorker
        from scholarflow_api.jobs.repository import get_job
        from scholarflow_api.agent_core import LocalHeuristicProvider

        class Local(LocalHeuristicProvider):
            def create_plan(self, task, project):
                draft = super().create_plan(task, project)
                draft.steps = [s for s in draft.steps if s.tool in ("create_plan", SEARCH, "save_artifact", "update_timeline")]
                return draft

        self.provider = Local()
        self.queue()
        with patch.object(literature, "request_text", side_effect=TimeoutError("fixture")):
            DurableWorker("one", retry_backoff_seconds=0).run_once()
        self.assertEqual(get_job(self.run_id).status, "retry_wait")
        DurableWorker("two").run_once()
        status = runs.get_agent_run_status(self.run_id)
        self.assertEqual([h.kind for h in status.search_history], ["initial", "retry"])
        self.assertEqual(len(set(h.step_id for h in status.search_history)), 2)
        self.assertEqual(status.action_mode, "local")
        self.assertEqual(self.stored()["bounded_agent"]["model_calls"], 0)
        self.assertEqual(len(status.plan_revisions), 1)
        self.assertEqual(status.report_status, "final")

    def test_argument_schema(self):
        payload = {"action": "tool", "tool": SEARCH, "arguments": self.args, "reasoning_summary": "short"}
        self.assertEqual(validate_agent_action_json(payload, allowed_tools={SEARCH}).arguments, self.args)
        for invalid in ({"sources": ["arxiv", "arxiv"]}, {"sources": ["web"]}, {"max_results": True},
                        {"max_results": 13}, {"url": "https://example.org"}, {"query": "/tmp/file"},
                        {"query": "x" * 121}, {"project_id": "p"}, {"budget": 9}, {"status": "done"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_agent_action_json({**payload, "arguments": invalid}, allowed_tools={SEARCH})
        for tool in ("direction_review", "research_memory_query", "save_artifact"):
            with self.assertRaises(ValueError):
                validate_agent_action_json({**payload, "tool": tool}, allowed_tools={tool})
