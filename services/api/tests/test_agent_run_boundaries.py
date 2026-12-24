"""Behavior and ownership at Agent service seams, not a source line budget."""
from __future__ import annotations

import ast
import copy
from pathlib import Path
import unittest

from scholarflow_api.services import agent_run_service as runs, workflow_response
from scholarflow_api.agent_core import AgentActionDecision, ToolContext, ToolResult, validate_agent_action_json


class RunBoundariesTest(unittest.TestCase):
    def test_runtime_dependencies_flow_toward_shared_rules(self):
        layers = (
            ("projection",), ("state",), ("progress",), ("actions", "dispatch", "terminal"),
            ("commands", "loop"), ("bounded", "deterministic"), ("service",),
        )
        ranks = {f"agent_run_{suffix}": i for i, names in enumerate(layers) for suffix in names}
        for name, rank in ranks.items():
            source = Path(runs.__file__).with_name(name + ".py").read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(source)):
                if not isinstance(node, (ast.ImportFrom, ast.Import)):
                    continue
                dependencies = [alias.name for alias in node.names]
                self.assertNotIn("*", dependencies)
                if isinstance(node, ast.ImportFrom):
                    dependencies.append(node.module or "")
                for dep in dependencies:
                    module = dep.split(".")[-1]
                    if module in ranks:
                        self.assertLess(ranks[module], rank, f"{name} imports {module}")

    def test_json_and_scripted_providers_share_authorization(self):
        from scholarflow_api.services.agent_run_actions import _validate_runtime_decision

        allowed = {"literature_search"}
        for action, tool, args, replan, valid in (
            ("tool", "literature_search", {"max_results": 1}, True, True),
            ("tool", "literature_search", {"max_results": True}, False, False),
            ("tool", "save_artifact", {}, False, False),
            ("fallback", "", {}, False, True),
            ("finish", "", {}, True, False),
            ("finish", "", {"query": "invalid"}, False, False),
        ):
            data = dict(action=action, tool=tool, arguments=args, replan=replan, reasoning_summary="test")
            with self.subTest(data=data):
                def check_json():
                    validate_agent_action_json(data, allowed_tools=allowed)

                def check_runtime():
                    _validate_runtime_decision(AgentActionDecision(**data), allowed)

                for check in (check_json, check_runtime):
                    if valid:
                        check()
                    else:
                        self.assertRaises(ValueError, check)

    def test_recovery_dispatch_and_merge_use_the_exact_authorized_id(self):
        steps = [{"id": name, "tool": "literature_search", "status": "queued"}
                 for name in ("prior", "approved")]
        plan = {"steps": steps, "bounded_agent": {"pending_step_id": "approved"}}
        selected = runs._step_for_tool(plan, "literature_search")
        self.assertIs(selected, steps[1])
        context = ToolContext("run", {}, "research", plan, step_id="approved")
        runs._apply_tool_result(context, plan, ToolResult("literature_search", "blocked", "empty"))
        self.assertEqual([s["status"] for s in steps], ["queued", "blocked"])
        self.assertIsNone(runs._step_for_tool(plan, "literature_search"))
        self.assertIsNone(runs._step_for_tool(plan, "save_artifact"))

    def test_checkpoint_import_preserves_both_budget_aliases_and_ownership(self):
        for counter in ("replans", "plan_revision_count"):
            plan = {"run_id": "r", "project_id": "p", "bounded_agent": {"budgets": {"max_steps": 3}}}
            newer = dict(plan, bounded_agent={"steps_executed": 2, counter: 2, "budgets": {"max_steps": 9}})
            runs.restore_bounded_checkpoint(plan, {"plan": newer})
            self.assertEqual(plan["bounded_agent"]["replans"], 2)
            self.assertEqual(plan["bounded_agent"]["plan_revision_count"], 2)
            self.assertEqual(plan["bounded_agent"]["budgets"], {"max_steps": 3})
            self.assertEqual(runs._bounded_state(plan)["trace"], [])
            self.assertNotIn("trace", newer["bounded_agent"])

    def test_stale_or_divergent_progress_cannot_erase_committed_steps(self):
        plan = {"project_id": "p", "run_id": "r", "updated_at": "2026-10-12T01:00:00+00:00",
                "steps": [{"id": "original", "tool": "literature_search", "status": "done"}]}
        state = runs._bounded_state(plan)
        state.update(steps_executed=1, trace=[{"step_id": "original"}],
                     revision_history=[{"revision_id": "rev1", "applied": True}])
        for key in ("date", "trace", "revision", "status", "tool", "id"):
            with self.subTest(key=key):
                candidate = copy.deepcopy(plan)
                incoming = candidate["bounded_agent"]
                incoming["steps_executed"] = 2
                if key == "date":
                    candidate["updated_at"] = "2026-10-11T23:00:00+00:00"
                elif key == "trace":
                    incoming["trace"][0]["step_id"] = "different"
                elif key == "revision":
                    incoming["revision_history"][0]["revision_id"] = "other"
                else:
                    candidate["steps"][0][key] = "queued"
                current = copy.deepcopy(plan)
                runs.restore_bounded_checkpoint(current, {"plan": candidate})
                self.assertEqual(current, plan)

    def test_checkpoint_cannot_grant_a_new_tool_or_rewrite_evidence_in_place(self):
        plan = {"project_id": "p", "run_id": "r", "steps": [
            {"id": "s", "tool": "literature_search", "status": "done"},
            {"id": "next", "tool": "direction_review", "status": "queued"},
        ]}
        state = runs._bounded_state(plan)
        state.update(steps_executed=1, search_history=[{"step_id": "s", "query": "original"}],
                     revision_history=[{"revision_id": "rev", "applied": False}])
        for field in ("insert", "replace", "history", "rev", "split", "missing", "malformed", "partial"):
            with self.subTest(field=field):
                current = copy.deepcopy(plan)
                candidate = copy.deepcopy(plan)
                incoming = candidate["bounded_agent"]
                incoming["steps_executed"] = 2
                snapshot = {"plan": candidate}
                if field == "insert":
                    candidate["steps"].append({"tool": "research_decision", "id": "new", "status": "queued"})
                elif field == "replace":
                    candidate["steps"][1]["tool"] = "save_artifact"
                elif field == "history":
                    incoming["search_history"][0]["query"] = "changed"
                elif field == "rev":
                    incoming["revision_history"][0]["applied"] = True
                elif field == "missing":
                    del candidate["steps"]
                elif field == "malformed":
                    incoming["steps_executed"] = "not-a-number"
                elif field == "partial":
                    incoming["trace"] = [None]
                else:
                    snapshot["bounded_agent"] = dict(incoming, steps_executed=3)
                runs.restore_bounded_checkpoint(current, snapshot)
                self.assertEqual(current, plan)

    def test_workflow_rules_and_historical_projection_are_shared_and_pure(self):
        for name in ("make_artifact_refs", "workflow_step_state", "literature_step_status",
                     "direction_step_status", "memory_step_status", "unique_strings"):
            self.assertIs(getattr(runs, name), getattr(workflow_response, name))
        from scholarflow_api.services.agent_run_projection import project_run_status

        plan = {"summary_metrics": {"experiment_status": "ready"},
                "tool_outputs": {"research_decision": {"experiment_status": "ready"}},
                "steps": [], "workflow_steps": []}
        before = copy.deepcopy(plan)
        result = project_run_status(
            {"id": "r", "project_id": "p", "status": "partial"}, plan,
            report_status="unknown", artifact_dict=None, artifact_refs_payload=[],
        )
        self.assertEqual(plan, before)
        self.assertEqual(result.summary_metrics["experiment_status"], "partial")
        self.assertIsNone(result.artifact)
        self.assertEqual(result.current_tool, "")
