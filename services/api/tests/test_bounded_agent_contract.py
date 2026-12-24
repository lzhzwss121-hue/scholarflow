from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from scholarflow_api.agent_core import (
    AgentActionDecision,
    AgentPlanDraft,
    ModelCallAudit,
    ToolRegistry,
    ToolResult,
    build_default_plan,
    validate_agent_action_json,
)
from scholarflow_api.api_helpers import insert_artifact_row
from scholarflow_api.database import get_connection, init_db, utc_now
from scholarflow_api.jobs.models import DurableJob
from scholarflow_api.literature import LiteratureSearchResult, PaperCandidate
from scholarflow_api.schemas import AgentExecuteRequest, AgentPlanRequest, ProjectCreate


class ScriptedProvider:
    name = "scripted"
    model = "scripted-bounded-v1"

    def __init__(self, chooser, *, plan_tools: tuple[str, ...] | None = None) -> None:
        self.chooser = chooser
        self.plan_tools = plan_tools
        self.observations: list[dict] = []

    def create_plan(self, task: str, project: dict) -> AgentPlanDraft:
        draft = build_default_plan(task, project, provider="scripted:bounded-v1")
        if self.plan_tools is not None:
            draft.steps = [step for step in draft.steps if step.tool in ("create_plan", *self.plan_tools)]
        draft.model_call = self._audit("create_plan")
        return draft

    def choose_next_action(self, observation, allowed_tools, budgets):
        self.observations.append(observation)
        decision = self.chooser(observation, allowed_tools, budgets)
        return AgentActionDecision(
            action=decision.action,
            tool=decision.tool,
            arguments=decision.arguments,
            reasoning_summary=decision.reasoning_summary,
            replan=decision.replan,
            audit=self._audit("choose_next_action"),
        )

    def _audit(self, purpose: str) -> ModelCallAudit:
        return ModelCallAudit(
            provider=self.name,
            model=self.model,
            purpose=purpose,
            prompt_version="bounded-test.v1",
            request_timestamp=utc_now(),
            latency_ms=1,
            response_status="success",
            requested_provider=self.name,
            requested_model=self.model,
            external_data_sent=False,
        )


class FakeExecution:
    def __init__(self) -> None:
        self.checkpoints: list[dict] = []

    def raise_if_cancelled(self) -> None:
        return

    def checkpoint(self, stage: str, progress: int, checkpoint: dict) -> None:
        self.checkpoints.append(
            {"stage": stage, "progress": progress, "checkpoint": checkpoint}
        )


class BoundedAgentContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.db_path = Path(self.tmpdir.name) / "bounded-agent.sqlite3"
        self.environment = patch.dict(
            os.environ,
            {
                "SCHOLARFLOW_DB_PATH": str(self.db_path),
                "SCHOLARFLOW_MODEL_PROVIDER": "local",
                "SCHOLARFLOW_RAG_EMBEDDING_PROVIDER": "local",
                "SCHOLARFLOW_ABSTRACT_TRANSLATION": "0",
                "SCHOLARFLOW_ALLOW_ABSTRACT_TRANSFER": "0",
                "OPENROUTER_API_KEY": "",
                "DEEPSEEK_API_KEY": "",
            },
        )
        self.environment.start()
        init_db()
        from scholarflow_api.main import create_project

        self.project = create_project(
            ProjectCreate(title="Bounded Agent Contract", keyword="evidence RAG")
        )

    def tearDown(self) -> None:
        self.environment.stop()
        self.tmpdir.cleanup()

    def _create_plan(
        self, provider: ScriptedProvider, *, max_steps: int = 8,
        task: str = "Find evidence and stop safely when it is insufficient.",
    ):
        with patch.dict(
            os.environ,
            {
                "SCHOLARFLOW_AGENT_MAX_STEPS": str(max_steps),
                "SCHOLARFLOW_AGENT_MAX_REPLANS": "2",
                "SCHOLARFLOW_AGENT_MAX_MODEL_CALLS": "12",
            },
        ), patch(
            "scholarflow_api.services.agent_plan_service.get_model_provider",
            return_value=provider,
        ):
            from scholarflow_api.services.agent_plan_service import create_agent_plan

            return create_agent_plan(
                AgentPlanRequest(
                    project_id=self.project.id,
                    task=task,
                )
            )

    def _run_production(
        self, *actions: str, papers: int = 0, max_steps: int = 8, focused: bool = False,
    ):
        """Exercise actual registry, worker, storage and API; the only external input is search."""
        from scholarflow_api import main
        from scholarflow_api.jobs.repository import get_job
        from scholarflow_api.jobs.worker import DurableWorker

        choices = iter(actions)
        offered = []

        def choose(_observation, allowed, _budget):
            offered.append({tool["name"] for tool in allowed})
            action = next(choices, "finish")
            if action in {"finish", "fallback"}:
                return AgentActionDecision(action, reasoning_summary=action)
            return AgentActionDecision("tool", action, reasoning_summary=f"run {action}")

        provider = ScriptedProvider(choose, plan_tools=actions if focused else None)
        if focused:
            self.project = main.create_project(ProjectCreate(title="Reading task", keyword="object hallucination"))
            plan = self._create_plan(provider, task="object hallucination baseline")
        elif actions:
            plan = self._create_plan(provider, max_steps=max_steps)
        else:
            plan = main.create_agent_plan(AgentPlanRequest(project_id=self.project.id, task="Test unmatched topics"))
        candidates = [
            PaperCandidate(
                title=f"Object Hallucination in Multimodal Large Language Models {index}",
                year=utc_now()[:4], authors="Synthetic", type="Method", venue="Test",
                source="fixture", url="", relation="", priority="High",
                abstract="Our study evaluates object hallucination of multimodal large language models "
                         "in complex natural scenes. Baseline: Greedy decoding.",
            )
            for index in range(papers)
        ]
        response = LiteratureSearchResult(self.project.keyword, [], candidates, [])
        with (
            patch("scholarflow_api.services.agent_run_service.get_model_provider", return_value=provider),
            patch("scholarflow_api.services.agent_tool_service.search_literature", return_value=response) as search,
            patch("scholarflow_api.direction_review.search_literature", return_value=response),
        ):
            start = main.execute_agent_run(plan.run_id, AgentExecuteRequest(confirmed=True))
            self.assertEqual(start.status, "running")
            self.assertIsNone(start.artifact)
            self.assertTrue(DurableWorker("report-worker").run_once())
            search.assert_called_once()
        job = get_job(plan.run_id)
        self.assertEqual(job.status, "completed", job.error)  # worker success does not imply research success
        api = main.get_agent_run_status(plan.run_id)
        with get_connection() as db:
            row = db.execute("SELECT * FROM agent_runs WHERE id=?", (plan.run_id,)).fetchone()
        stored = json.loads(row["plan_json"])
        self.assertEqual(job.result["status"], api.status)
        self.assertEqual(row["status"], api.status)
        self.assertEqual(row["result_artifact_id"], api.artifact.id if api.artifact else None)
        self.assertEqual(api.result_artifact_id, row["result_artifact_id"])
        self.assertEqual(api.project_id, row["project_id"])
        self.assertEqual(api.plan_artifact_id, row["plan_artifact_id"])
        self.assertEqual([(s["tool"], s["status"]) for s in stored["steps"]], [(s.tool, s.status) for s in api.steps])
        self.assertEqual(api.current_tool, "")
        self.assertTrue(api.completed_at)
        self.assertEqual(api.run_status_summary, stored["run_status_summary"])
        self.assertEqual(api.summary_metrics, stored["summary_metrics"])
        self.assertEqual([step.model_dump() for step in api.workflow_steps], stored["workflow_steps"])
        self.assertEqual([ref.model_dump() for ref in api.artifact_refs], stored["artifact_refs"])
        return api, stored, offered

    def _assert_report(self, api, stored):
        from scholarflow_api import main

        self.assertIsNotNone(api.artifact)
        saved = main.get_artifact(api.artifact.id)
        self.assertEqual(saved, api.artifact)
        report = json.loads(saved.content_json)
        self.assertEqual(report["plan"], stored)
        self.assertEqual(report["bounded_agent"]["trace"], stored["bounded_agent"]["trace"])
        self.assertEqual(report["artifact_role"], "final_report")
        self.assertEqual(report["producer"], "save_artifact")
        self.assertEqual(report["project_id"], self.project.id)
        self.assertEqual(report["run_id"], api.run_id)
        self.assertEqual(report["status"], api.status)
        self.assertEqual(api.report_status, "final")
        self.assertEqual(api.result_artifact_id, saved.id)
        self.assertEqual(report["result_artifact_id"], saved.id)
        self.assertEqual(report["tool_outputs"]["save_artifact"]["artifact_id"], saved.id)
        self.assertNotIn(saved.id, [ref.id for ref in api.artifact_refs])
        self.assertNotIn(api.plan_artifact_id, [ref.id for ref in api.artifact_refs])
        for key in ("summary_metrics", "run_status_summary", "workflow_steps", "artifact_refs",
                    "tool_outputs", "warnings", "completed_at", "paper_count", "report_status"):
            self.assertEqual(report[key], stored[key], key)
        self.assertNotIn("search_mock_papers", report["tool_outputs"])
        self.assertIn(f"Status: {api.status}", saved.content_markdown)
        self.assertIn(api.run_status_summary, saved.content_markdown)
        self.assertIn(f"Evidence: {api.summary_metrics['evidence_status']}", saved.content_markdown)
        self.assertIn(f"Experiment readiness: {api.summary_metrics['experiment_status']}", saved.content_markdown)
        self.assertNotIn("mock paper candidates were used", saved.content_markdown)
        for step in api.steps:
            self.assertIn(f"- [{step.status}] {step.title} -> `{step.tool}`", saved.content_markdown)
        for event in report["bounded_agent"]["trace"]:
            action = event.get("selected_tool") or event["action"]
            self.assertIn(f"- {event['index']}. `{action}` · {event['result']['status']}", saved.content_markdown)
        return report

    def test_zero_hit_report_matches_run_timeline_and_actual_tool_observations(self) -> None:
        from scholarflow_api import main

        actions = ("literature_search", "save_artifact", "update_timeline")
        api, stored, offered = self._run_production(*actions, max_steps=len(actions))
        self.assertEqual(api.status, "partial")
        self.assertIn("no_reliable_hit", api.run_status_summary)
        self.assertEqual(api.summary_metrics["evidence_status"], "no_reliable_hit")
        self.assertEqual(api.summary_metrics["experiment_status"], "not_run")
        self.assertEqual({s.step_id: s.status for s in api.workflow_steps}, {"paper-table": "blocked"})
        self.assertEqual([step.status for step in api.steps], [
            "done", "blocked", "blocked", "blocked", "blocked", "done", "done",
        ])
        executed = [(event.tool, event.status) for event in main.get_project_timeline(self.project.id)
                    if event.tool in {s.tool for s in api.steps} and event.status not in {"queued", "running"}]
        self.assertCountEqual(executed, [
            ("literature_search", "blocked"), ("save_artifact", "done"), ("update_timeline", "done"),
        ])
        self.assertEqual([item["selected_tool"] for item in stored["bounded_agent"]["trace"]], list(actions))
        report = self._assert_report(api, stored)
        self.assertEqual(len(offered), 3)
        self.assertNotIn("update_timeline", offered[1])
        self.assertEqual(offered[2], {"update_timeline"})
        self.assertEqual(len(api.artifact_refs), 1)
        self.assertEqual(report["tool_outputs"]["literature_search"]["artifact_id"], api.artifact_refs[0].id)
        self.assertNotIn("bounded_agent", json.loads(main.get_artifact(api.artifact_refs[0].id).content_json))
        self.assertIn("no_reliable_hit", api.artifact.content_markdown)
        self.assertIn("`direction_review` · not run", api.artifact.content_markdown)
        unexecuted = {"direction_review", "research_memory_query", "research_decision"}
        self.assertFalse(unexecuted & report["tool_outputs"].keys())

    def _assert_no_report(self, api, stored, expected_titles):
        from scholarflow_api import main

        self.assertEqual(api.status, "partial")
        self.assertIsNone(api.artifact, "A search or memory result is never a final Agent report")
        self.assertIsNone(api.result_artifact_id)
        self.assertEqual(api.report_status, "missing")
        self.assertEqual(api.summary_metrics["evidence_status"], "no_reliable_hit")
        self.assertCountEqual([ref.title for ref in api.artifact_refs], expected_titles)
        self.assertNotIn("search_mock_papers", stored["tool_outputs"])
        self.assertNotIn("save_artifact", stored["tool_outputs"])
        for ref in api.artifact_refs:
            intermediate = json.loads(main.get_artifact(ref.id).content_json)
            self.assertNotIn("bounded_agent", intermediate)
            self.assertNotEqual(intermediate.get("artifact_role"), "final_report")
        executed = [(event.tool, event.status) for event in main.get_project_timeline(self.project.id)
                    if event.tool in {s.tool for s in api.steps} and event.status not in {"queued", "running"}]
        self.assertCountEqual(executed, [(name, "blocked") for name in stored["tool_outputs"]])
        for step in api.steps:
            if step.tool in {"save_artifact", "update_timeline"}:
                self.assertEqual(step.status, "blocked")

    def test_finish_after_search_cannot_promote_empty_paper_table(self) -> None:
        api, stored, offered = self._run_production("literature_search", "finish")
        self._assert_no_report(api, stored, [f"agent_literature_search_{api.run_id}.md"])
        self.assertEqual(len(offered), 2)
        self.assertNotIn("update_timeline", offered[-1])
        self.assertEqual(stored["bounded_agent"]["trace"][-1]["action"], "finish")
        self.assertEqual(stored["bounded_agent"]["trace"][-1]["result"]["status"], "blocked")
        self.assertEqual(stored["bounded_agent"]["steps_executed"], 1)

    def test_finish_after_memory_cannot_promote_intermediate_answer(self) -> None:
        api, stored, offered = self._run_production("literature_search", "research_memory_query", "finish")
        self._assert_no_report(api, stored, [
            f"agent_literature_search_{api.run_id}.md", f"agent_research_memory_answer_{api.run_id}.md",
        ])
        self.assertEqual(len(offered), 3)
        self.assertNotIn("update_timeline", offered[-1])
        self.assertEqual(stored["tool_outputs"]["research_memory_query"]["answer_status"], "blocked")
        self.assertEqual(stored["bounded_agent"]["trace"][-1]["action"], "finish")
        self.assertEqual(stored["bounded_agent"]["trace"][-1]["result"]["status"], "blocked")
        self.assertEqual(stored["bounded_agent"]["steps_executed"], 2)

    def test_search_budget_exhaustion_leaves_only_the_unchanged_paper_table(self) -> None:
        api, stored, offered = self._run_production("literature_search", max_steps=1)
        self._assert_no_report(api, stored, [f"agent_literature_search_{api.run_id}.md"])
        self.assertEqual(len(offered), 1)
        self.assertEqual(stored["bounded_agent"]["stop_reason"], "max_steps budget reached")

    def test_budget_stop_after_save_does_not_publish_a_draft_or_claim_timeline(self) -> None:
        from scholarflow_api import main

        api, stored, offered = self._run_production("literature_search", "save_artifact", max_steps=2)
        self.assertEqual((api.status, api.report_status), ("partial", "draft"))
        self.assertIsNone(api.artifact)
        self.assertIsNone(api.result_artifact_id)
        self.assertEqual(len(offered), 2)
        self.assertEqual(stored["bounded_agent"]["stop_reason"], "max_steps budget reached")
        self.assertNotIn("update_timeline", stored["tool_outputs"])
        self.assertEqual({s.tool: s.status for s in api.steps}["update_timeline"], "blocked")
        draft = main.get_artifact(stored["tool_outputs"]["save_artifact"]["artifact_id"])
        self.assertNotIn(draft.id, [ref.id for ref in api.artifact_refs])
        self.assertEqual(json.loads(draft.content_json)["artifact_role"], "report_draft")
        self.assertNotIn("Status: completed", draft.content_markdown)

    def test_save_then_finish_or_no_remaining_tool_never_invents_timeline(self) -> None:
        for actions, focused in (
            (("literature_search", "save_artifact", "finish"), False),
            (("literature_search", "save_artifact"), True),
        ):
            with self.subTest(actions=actions):
                api, stored, offered = self._run_production(*actions, focused=focused)
                self.assertEqual(api.status, "partial")
                self.assertEqual(len(offered), len(actions))
                report = self._assert_report(api, stored)
                self.assertNotIn("update_timeline", report["tool_outputs"])
                expected = [] if focused else ["blocked"]
                self.assertEqual([step.status for step in api.steps if step.tool == "update_timeline"], expected)

    def test_completed_reading_report_survives_repeated_execute_without_duplication(self) -> None:
        from scholarflow_api import main
        from scholarflow_api.jobs.repository import get_job

        api, stored, _ = self._run_production(
            "literature_search", "direction_review", "save_artifact", "update_timeline",
            focused=True, papers=10,
        )
        self.assertEqual(api.status, "completed")
        self.assertEqual(api.summary_metrics["evidence_status"], "relevant_readings")
        self.assertEqual(api.paper_count, 10)
        self.assertEqual(stored["tool_outputs"]["direction_review"]["relevant_read_count"], 10)
        self.assertTrue(all(s.status == "done" for s in api.steps))
        self._assert_report(api, stored)
        replay = main.execute_agent_run(api.run_id, AgentExecuteRequest(confirmed=True))
        self.assertEqual(replay.report_status, "final")
        self.assertEqual(replay.result_artifact_id, api.artifact.id)
        self.assertEqual(replay.artifact, api.artifact)
        self.assertEqual(get_job(api.run_id).status, "completed")
        self.assertEqual(main.get_agent_run_status(api.run_id), api)
        with get_connection() as db:
            rows = db.execute("SELECT id FROM artifacts WHERE project_id=? AND title=?",
                              (self.project.id, api.artifact.title)).fetchall()
        self.assertEqual([row["id"] for row in rows], [api.artifact.id])

    def test_source_only_memory_answer_is_not_no_reliable_hit(self) -> None:
        api, stored, _ = self._run_production(
            "literature_search", "research_memory_query", "save_artifact", "update_timeline",
            focused=True, papers=5,
        )
        memory = stored["tool_outputs"]["research_memory_query"]
        self.assertEqual(memory["reliability_status"], "reliable")
        self.assertEqual(memory["memory_hit_count"], 0)
        self.assertGreater(memory["raw_chunk_count"], 0)
        self.assertEqual(memory["answer_status"], "complete")
        self.assertEqual(api.summary_metrics["evidence_status"], "reliable")
        self.assertNotIn("no_reliable_hit", api.run_status_summary)
        self.assertEqual(api.status, "completed_with_warnings")
        self.assertTrue(api.warnings)
        self._assert_report(api, stored)
        self.assertIn(
            f"0 memories, {memory['raw_chunk_count']} source chunks, answer=complete",
            api.artifact.content_markdown,
        )

    def _assert_empty_deterministic_graph(self, *actions):
        api, stored, _ = self._run_production(*actions)
        self.assertEqual(api.execution_mode, "deterministic_tool_graph")
        self.assertEqual(api.status, "partial")
        workflow = {s.step_id: s.status for s in api.workflow_steps}
        self.assertEqual(workflow["paper-table"], "blocked")
        self.assertEqual(workflow["direction-review"], "blocked")
        self.assertEqual(workflow["paper-memory"], "blocked")
        self.assertEqual(workflow["experiment-planner"], "blocked")
        metrics = {s.tool: s.metrics for s in api.steps}
        self.assertEqual(metrics["literature_search"]["tool_result_status"], "blocked")
        self.assertEqual(metrics["research_memory_query"]["tool_result_status"], "blocked")
        self.assertEqual(metrics["direction_review"]["tool_result_status"], "blocked")
        report = self._assert_report(api, stored)
        self.assertEqual(report["tool_outputs"]["research_decision"]["experiment_status"], "blocked")
        self.assertEqual(api.summary_metrics["experiment_status"], "blocked")
        self.assertIn("experiment=blocked", api.artifact.content_markdown)
        self.assertNotIn("experiment plan generated", api.artifact.content_markdown)
        self.assertNotIn("已精读十篇", api.artifact.content_markdown)
        self.assertNotIn("实验方案已生成", api.artifact.content_markdown)
        self.assertIn("blocked", api.artifact.content_markdown)

    def test_fallback_keeps_observations_without_fabricating_mock_search(self) -> None:
        self._assert_empty_deterministic_graph("literature_search", "fallback")

    def test_deterministic_execution_is_not_evidence_or_experiment_readiness(self) -> None:
        self._assert_empty_deterministic_graph()

    def test_unbound_legacy_result_is_unknown_and_not_rewritten_on_read_or_execute(self) -> None:
        from scholarflow_api import main

        plan = self._create_plan(ScriptedProvider(None))
        with get_connection() as db:
            legacy = json.loads(db.execute(
                "SELECT plan_json FROM agent_runs WHERE id=?", (plan.run_id,),
            ).fetchone()["plan_json"])
            for field in ("run_id", "project_id", "report_status", "result_artifact_id"):
                legacy.pop(field, None)
            original = insert_artifact_row(
                connection=db, project_id=self.project.id, title=f"agent_run_{plan.run_id}.md",
                kind="markdown", content_markdown="# Old result", content_json="{}",
                diff="Legacy export without provenance", now=utc_now(),
            )
            db.execute("UPDATE agent_runs SET status='completed', plan_json=?, result_artifact_id=? WHERE id=?",
                       (json.dumps(legacy), original["id"], plan.run_id))
        for response in (
            main.get_agent_run_status(plan.run_id),
            main.execute_agent_run(plan.run_id, AgentExecuteRequest(confirmed=True)),
        ):
            self.assertEqual(response.report_status, "unknown")
            self.assertIsNone(response.artifact)
        with get_connection() as db:
            saved = db.execute("SELECT * FROM artifacts WHERE id=?", (original["id"],)).fetchone()
            row = db.execute(
                "SELECT plan_json, result_artifact_id FROM agent_runs WHERE id=?", (plan.run_id,),
            ).fetchone()
        self.assertEqual(dict(saved), original)
        self.assertEqual(json.loads(row["plan_json"]), legacy)
        self.assertEqual(row["result_artifact_id"], original["id"])

    def test_status_api_revalidates_export_ownership_before_returning_content(self) -> None:
        from scholarflow_api import main

        api, stored, _ = self._run_production("literature_search", "save_artifact", "update_timeline")
        report = self._assert_report(api, stored)
        for key, foreign in (
            ("run_id", "other_run"), ("project_id", "other_project"), ("producer", "literature_search"),
            ("artifact_role", "report_draft"), ("status", "completed"),
        ):
            with self.subTest(key=key):
                tampered = json.dumps({**report, key: foreign})
                with get_connection() as db:
                    db.execute("UPDATE artifacts SET content_json=? WHERE id=?", (tampered, api.result_artifact_id))
                read = main.get_agent_run_status(api.run_id)
                self.assertEqual(read.report_status, "unknown")
                self.assertIsNone(read.result_artifact_id)
                self.assertIsNone(read.artifact)
                self.assertEqual(main.get_artifact(api.result_artifact_id).content_json, tampered)

    def _registry_builder(
        self,
        calls: list[str],
        *,
        literature_status: str = "partial",
        literature_raises: bool = False,
        memory_hits: int = 1,
    ):
        def build(connection):
            registry = ToolRegistry()

            def create_plan(_context):
                return ToolResult("create_plan", "success", "plan exists")

            def literature(_context):
                calls.append("literature_search")
                if literature_raises:
                    raise RuntimeError("temporary literature failure")
                papers = (
                    [{"id": "paper-contract", "title": "Contract Paper"}]
                    if literature_status != "blocked"
                    else []
                )
                return ToolResult(
                    "literature_search",
                    literature_status,
                    "literature observation",
                    data={
                        "papers": papers,
                        "paper_count": len(papers),
                        "errors": ["partial fixture"] if literature_status == "partial" else [],
                        "relevance_coverage": {"returned_count": len(papers)},
                    },
                )

            def memory(_context):
                calls.append("research_memory_query")
                return ToolResult(
                    "research_memory_query",
                    "success" if memory_hits else "blocked",
                    "memory observation",
                    data={
                        "hit_count": memory_hits,
                        "memory_hit_count": memory_hits,
                        "reliability_status": (
                            "reliable" if memory_hits else "no_reliable_hit"
                        ),
                    },
                )

            def save(context):
                calls.append("save_artifact")
                artifact = insert_artifact_row(
                    connection=connection,
                    project_id=context.project["id"],
                    title=f"agent_run_{context.run_id}.md",
                    kind="markdown",
                    content_markdown="# Bounded result",
                    content_json=json.dumps({
                        "run_id": context.run_id, "project_id": context.project["id"],
                        "artifact_role": "report_draft", "producer": "save_artifact",
                    }),
                    diff="+ bounded agent contract artifact",
                    now=utc_now(),
                )
                return ToolResult(
                    "save_artifact",
                    "success",
                    "saved",
                    data={"artifact_id": artifact["id"], "artifact": artifact},
                )

            def timeline(context):
                calls.append("update_timeline")
                return ToolResult(
                    "update_timeline",
                    "success",
                    "timeline updated",
                    data={"artifact_id": context.artifact_id},
                )

            registry.register("create_plan", create_plan, "create plan")
            registry.register("literature_search", literature, "search literature")
            registry.register(
                "direction_review",
                lambda _context: ToolResult("direction_review", "blocked", "not selected"),
                "review direction",
            )
            registry.register("research_memory_query", memory, "query memory")
            registry.register(
                "research_decision",
                lambda _context: ToolResult("research_decision", "blocked", "not selected"),
                "research decision",
            )
            registry.register("save_artifact", save, "save result")
            registry.register("update_timeline", timeline, "update timeline")
            return registry

        return build

    def test_tool_result_changes_the_next_model_selected_tool(self) -> None:
        calls: list[str] = []

        def chooser(observation, _allowed, _budgets):
            last = observation.get("last_tool_result") or {}
            tool = str(last.get("tool") or "")
            status = str(last.get("status") or "")
            if not tool:
                return AgentActionDecision("tool", "literature_search", reasoning_summary="observe papers")
            if tool == "literature_search" and status == "partial":
                return AgentActionDecision("tool", "research_memory_query", reasoning_summary="partial search requires memory")
            if tool == "research_memory_query":
                return AgentActionDecision("tool", "save_artifact", reasoning_summary="save bounded result")
            return AgentActionDecision("tool", "update_timeline", reasoning_summary="finish timeline")

        provider = ScriptedProvider(chooser)
        plan = self._create_plan(provider)
        self.assertEqual(plan.execution_mode, "bounded_observe_reason_act")

        with patch(
            "scholarflow_api.services.agent_run_service.get_model_provider",
            return_value=provider,
        ), patch(
            "scholarflow_api.services.agent_run_service.build_agent_tool_registry",
            side_effect=self._registry_builder(calls),
        ):
            from scholarflow_api.services.agent_run_service import execute_agent_run, run_agent_loop

            execute_agent_run(plan.run_id, AgentExecuteRequest(confirmed=True))
            result = run_agent_loop(plan.run_id, execution=FakeExecution())

        self.assertEqual(
            calls,
            [
                "literature_search",
                "research_memory_query",
                "save_artifact",
                "update_timeline",
            ],
        )
        self.assertEqual(
            provider.observations[1]["last_tool_result"]["status"],
            "partial",
        )
        self.assertEqual(result["status"], "partial")
        with get_connection() as connection:
            row = connection.execute(
                "SELECT plan_json FROM agent_runs WHERE id = ?", (plan.run_id,)
            ).fetchone()
            artifact_row = connection.execute(
                "SELECT content_json FROM artifacts WHERE title = ?",
                (f"agent_run_{plan.run_id}.md",),
            ).fetchone()
        stored = json.loads(row["plan_json"])
        self.assertEqual(len(stored["bounded_agent"]["trace"]), 4)
        artifact_payload = json.loads(artifact_row["content_json"])
        self.assertEqual(
            len(artifact_payload["bounded_agent"]["trace"]),
            4,
        )

    def test_retryable_failure_allows_one_bounded_replan(self) -> None:
        calls: list[str] = []

        def chooser(observation, _allowed, _budgets):
            last = observation.get("last_tool_result") or {}
            if last.get("status") == "retryable_error":
                return AgentActionDecision(
                    "tool",
                    "research_memory_query",
                    reasoning_summary="use memory after transient failure",
                    replan=True,
                )
            return AgentActionDecision(
                "tool",
                "literature_search",
                reasoning_summary="try literature first",
            )

        provider = ScriptedProvider(chooser)
        plan = self._create_plan(provider, max_steps=2)
        with patch(
            "scholarflow_api.services.agent_run_service.get_model_provider",
            return_value=provider,
        ), patch(
            "scholarflow_api.services.agent_run_service.build_agent_tool_registry",
            side_effect=self._registry_builder(calls, literature_raises=True),
        ):
            from scholarflow_api.services.agent_run_service import execute_agent_run, run_agent_loop

            execute_agent_run(plan.run_id, AgentExecuteRequest(confirmed=True))
            result = run_agent_loop(plan.run_id, execution=FakeExecution())

        self.assertEqual(calls, ["literature_search", "research_memory_query"])
        self.assertEqual(result["status"], "partial")
        with get_connection() as connection:
            stored = json.loads(
                connection.execute(
                    "SELECT plan_json FROM agent_runs WHERE id = ?", (plan.run_id,)
                ).fetchone()["plan_json"]
            )
            revision_row = connection.execute(
                "SELECT * FROM plan_revisions WHERE run_id = ?",
                (plan.run_id,),
            ).fetchone()
        self.assertEqual(stored["bounded_agent"]["replans"], 1)
        self.assertEqual(stored["bounded_agent"]["plan_revision_count"], 1)
        self.assertIsNotNone(revision_row)
        previous_order = [
            step["id"]
            for step in json.loads(revision_row["previous_remaining_steps_json"])
        ]
        revised_order = [
            step["id"]
            for step in json.loads(revision_row["revised_remaining_steps_json"])
        ]
        self.assertNotEqual(previous_order, revised_order)
        self.assertEqual(
            json.loads(revision_row["validation_result_json"])["status"],
            "accepted",
        )
        self.assertTrue(revision_row["source_tool_result_id"])
        self.assertEqual(
            revision_row["deterministic_fallback_reason"],
            "provider_has_no_plan_revision",
        )
        self.assertEqual(
            stored["bounded_agent"]["active_revision_id"],
            revision_row["id"],
        )
        self.assertEqual(stored["bounded_agent"]["stop_reason"], "max_steps budget reached")

    def test_plan_revision_limit_stops_honestly_after_repeated_retryable_errors(self) -> None:
        calls: list[str] = []

        def chooser(_observation, _allowed, _budgets):
            return AgentActionDecision(
                "tool",
                "literature_search",
                reasoning_summary="retry only within the revision budget",
            )

        provider = ScriptedProvider(chooser)
        with patch.dict(
            os.environ,
            {
                "SCHOLARFLOW_AGENT_MAX_STEPS": "6",
                "SCHOLARFLOW_AGENT_MAX_REPLANS": "1",
                "SCHOLARFLOW_AGENT_MAX_MODEL_CALLS": "12",
            },
        ), patch(
            "scholarflow_api.services.agent_plan_service.get_model_provider",
            return_value=provider,
        ):
            from scholarflow_api.services.agent_plan_service import create_agent_plan

            response = create_agent_plan(
                AgentPlanRequest(
                    project_id=self.project.id,
                    task="Stop after the bounded revision budget.",
                )
            )
        with patch(
            "scholarflow_api.services.agent_run_service.get_model_provider",
            return_value=provider,
        ), patch(
            "scholarflow_api.services.agent_run_service.build_agent_tool_registry",
            side_effect=self._registry_builder(calls, literature_raises=True),
        ):
            from scholarflow_api.services.agent_run_service import execute_agent_run, run_agent_loop

            execute_agent_run(response.run_id, AgentExecuteRequest(confirmed=True))
            result = run_agent_loop(response.run_id, execution=FakeExecution())

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reason"], "max_plan_revisions budget reached")
        with get_connection() as connection:
            revision_count = connection.execute(
                "SELECT COUNT(*) FROM plan_revisions WHERE run_id = ?",
                (response.run_id,),
            ).fetchone()[0]
        self.assertEqual(revision_count, 1)

    def test_unregistered_tool_and_evidence_tampering_are_rejected(self) -> None:
        base = {
            "action": "tool",
            "tool": "shell",
            "arguments": {},
            "reasoning_summary": "attempt unregistered tool",
            "replan": False,
        }
        with self.assertRaisesRegex(ValueError, "tool_not_allowed"):
            validate_agent_action_json(base, allowed_tools={"literature_search"})

        tampered = {
            **base,
            "tool": "literature_search",
            "arguments": {"evidence_level": "full_text", "page": 7},
        }
        with self.assertRaisesRegex(ValueError, "forbidden_control_fields"):
            validate_agent_action_json(
                tampered,
                allowed_tools={"literature_search"},
            )

        forced_complete = {
            **base,
            "tool": "literature_search",
            "status": "complete",
        }
        with self.assertRaisesRegex(ValueError, "extra_fields"):
            validate_agent_action_json(
                forced_complete,
                allowed_tools={"literature_search"},
            )

    def test_tool_result_status_vocabulary_is_closed(self) -> None:
        for status in (
            "success",
            "partial",
            "blocked",
            "retryable_error",
            "fatal_error",
        ):
            self.assertEqual(
                ToolResult("literature_search", status, "contract").status,
                status,
            )
        with self.assertRaisesRegex(ValueError, "Invalid ToolResult status"):
            ToolResult("literature_search", "complete", "model tried completion")

    def test_max_steps_stops_without_claiming_completion(self) -> None:
        calls: list[str] = []
        provider = ScriptedProvider(
            lambda _observation, _allowed, _budgets: AgentActionDecision(
                "tool", "literature_search", reasoning_summary="one allowed step"
            )
        )
        plan = self._create_plan(provider, max_steps=1)
        with patch(
            "scholarflow_api.services.agent_run_service.get_model_provider",
            return_value=provider,
        ), patch(
            "scholarflow_api.services.agent_run_service.build_agent_tool_registry",
            side_effect=self._registry_builder(calls),
        ):
            from scholarflow_api.services.agent_run_service import execute_agent_run, run_agent_loop

            execute_agent_run(plan.run_id, AgentExecuteRequest(confirmed=True))
            result = run_agent_loop(plan.run_id, execution=FakeExecution())

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reason"], "max_steps budget reached")
        self.assertEqual(calls, ["literature_search"])

    def test_job_checkpoint_restores_completed_bounded_progress(self) -> None:
        calls: list[str] = []
        provider = ScriptedProvider(
            lambda _observation, _allowed, _budgets: AgentActionDecision(
                "finish", reasoning_summary="checkpoint is complete"
            )
        )
        response = self._create_plan(provider, max_steps=1)
        with get_connection() as connection:
            row = connection.execute(
                "SELECT * FROM agent_runs WHERE id = ?", (response.run_id,)
            ).fetchone()
            db_plan = json.loads(row["plan_json"])
            db_plan["user_confirmed"] = True
            connection.execute(
                "UPDATE agent_runs SET status = 'running', plan_json = ? WHERE id = ?",
                (json.dumps(db_plan), response.run_id),
            )
        checkpoint_plan = json.loads(json.dumps(db_plan))
        checkpoint_plan["bounded_agent"]["steps_executed"] = 1
        checkpoint_plan["bounded_agent"]["trace"] = [
            {"index": 1, "result": {"tool": "literature_search", "status": "success"}}
        ]
        checkpoint_plan["tool_outputs"] = {
            "literature_search": {"paper_count": 1, "artifact_id": ""}
        }
        for step in checkpoint_plan["steps"]:
            if step["tool"] == "literature_search":
                step["status"] = "done"
        job = DurableJob(
            id=response.run_id,
            project_id=self.project.id,
            session_id=response.session_id,
            job_type="agent_run",
            payload={"run_id": response.run_id},
            status="running",
            stage="literature_search",
            progress=30,
            attempts=2,
            max_attempts=3,
            lease_owner="worker-restarted",
            lease_until=None,
            heartbeat_at=None,
            cancellation_requested=False,
            checkpoint={"plan": checkpoint_plan, "bounded_agent": checkpoint_plan["bounded_agent"]},
            result=None,
            error="",
            next_attempt_at=None,
            dedupe_key=f"agent_run:{response.run_id}",
            created_at=utc_now(),
            updated_at=utc_now(),
            completed_at=None,
        )
        with patch(
            "scholarflow_api.services.agent_run_service.get_model_provider",
            return_value=provider,
        ), patch(
            "scholarflow_api.services.agent_run_service.build_agent_tool_registry",
            side_effect=self._registry_builder(calls),
        ):
            from scholarflow_api.services.agent_run_service import run_agent_job

            result = run_agent_job(job, FakeExecution())

        self.assertEqual(result["status"], "partial")
        self.assertEqual(calls, [])
        with get_connection() as connection:
            restored = json.loads(
                connection.execute(
                    "SELECT plan_json FROM agent_runs WHERE id = ?", (response.run_id,)
                ).fetchone()["plan_json"]
            )
        self.assertEqual(restored["bounded_agent"]["steps_executed"], 1)
        self.assertEqual(len(restored["bounded_agent"]["trace"]), 1)

    def test_no_reliable_evidence_finishes_partial_with_no_reliable_hit(self) -> None:
        calls: list[str] = []

        def chooser(observation, _allowed, _budgets):
            tool = str((observation.get("last_tool_result") or {}).get("tool") or "")
            if not tool:
                return AgentActionDecision("tool", "literature_search", reasoning_summary="search")
            if tool == "literature_search":
                return AgentActionDecision("tool", "save_artifact", reasoning_summary="save refusal")
            return AgentActionDecision("tool", "update_timeline", reasoning_summary="record refusal")

        provider = ScriptedProvider(chooser)
        response = self._create_plan(provider)
        with patch(
            "scholarflow_api.services.agent_run_service.get_model_provider",
            return_value=provider,
        ), patch(
            "scholarflow_api.services.agent_run_service.build_agent_tool_registry",
            side_effect=self._registry_builder(
                calls,
                literature_status="blocked",
                memory_hits=0,
            ),
        ):
            from scholarflow_api.services.agent_run_service import execute_agent_run, run_agent_loop

            execute_agent_run(response.run_id, AgentExecuteRequest(confirmed=True))
            result = run_agent_loop(response.run_id, execution=FakeExecution())

        self.assertEqual(result["status"], "partial")
        with get_connection() as connection:
            row = connection.execute(
                "SELECT status, plan_json FROM agent_runs WHERE id = ?", (response.run_id,)
            ).fetchone()
        self.assertEqual(row["status"], "partial")
        self.assertIn("no_reliable_hit", json.loads(row["plan_json"])["run_status_summary"])

    def test_local_provider_dispatches_to_deterministic_fallback(self) -> None:
        from scholarflow_api.services.agent_plan_service import create_agent_plan
        from scholarflow_api.services.agent_run_service import run_agent_loop

        response = create_agent_plan(
            AgentPlanRequest(project_id=self.project.id, task="Local bounded fallback")
        )
        self.assertEqual(response.execution_mode, "deterministic_tool_graph")
        with patch(
            "scholarflow_api.services.agent_run_service.run_deterministic_agent_loop",
            return_value={"run_id": response.run_id, "status": "partial"},
        ) as fallback:
            result = run_agent_loop(response.run_id)
        fallback.assert_called_once_with(response.run_id, execution=None)
        self.assertEqual(result["status"], "partial")

    def test_external_and_tool_actions_require_user_confirmation(self) -> None:
        provider = ScriptedProvider(
            lambda _observation, _allowed, _budgets: AgentActionDecision(
                "tool", "literature_search", reasoning_summary="search"
            )
        )
        response = self._create_plan(provider)
        from scholarflow_api.services.agent_run_service import execute_agent_run

        with self.assertRaisesRegex(HTTPException, "requires confirmation"):
            execute_agent_run(
                response.run_id,
                AgentExecuteRequest(confirmed=False),
            )
        with get_connection() as connection:
            row = connection.execute(
                "SELECT status, plan_json FROM agent_runs WHERE id = ?",
                (response.run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "planned")
        self.assertFalse(json.loads(row["plan_json"])["user_confirmed"])

    def test_repeated_execute_does_not_duplicate_bounded_result_artifact(self) -> None:
        calls: list[str] = []

        def chooser(observation, _allowed, _budgets):
            tool = str((observation.get("last_tool_result") or {}).get("tool") or "")
            if not tool:
                return AgentActionDecision("tool", "literature_search", reasoning_summary="search")
            if tool == "literature_search":
                return AgentActionDecision("tool", "research_memory_query", reasoning_summary="memory")
            if tool == "research_memory_query":
                return AgentActionDecision("tool", "save_artifact", reasoning_summary="save")
            return AgentActionDecision("tool", "update_timeline", reasoning_summary="timeline")

        provider = ScriptedProvider(chooser)
        response = self._create_plan(provider)
        with patch(
            "scholarflow_api.services.agent_run_service.get_model_provider",
            return_value=provider,
        ), patch(
            "scholarflow_api.services.agent_run_service.build_agent_tool_registry",
            side_effect=self._registry_builder(calls),
        ):
            from scholarflow_api.services.agent_run_service import execute_agent_run, run_agent_loop

            execute_agent_run(response.run_id, AgentExecuteRequest(confirmed=True))
            run_agent_loop(response.run_id, execution=FakeExecution())
            repeated = execute_agent_run(
                response.run_id,
                AgentExecuteRequest(confirmed=True),
            )

        with get_connection() as connection:
            artifact_count = connection.execute(
                "SELECT COUNT(*) AS count FROM artifacts WHERE title = ?",
                (f"agent_run_{response.run_id}.md",),
            ).fetchone()["count"]
            job_count = connection.execute(
                "SELECT COUNT(*) AS count FROM jobs WHERE id = ?",
                (response.run_id,),
            ).fetchone()["count"]
        self.assertEqual(repeated.status, "partial")
        self.assertEqual(artifact_count, 1)
        self.assertEqual(job_count, 1)


if __name__ == "__main__":
    unittest.main()
