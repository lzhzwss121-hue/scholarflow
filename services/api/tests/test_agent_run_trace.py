"""Regression coverage for the migration oracle, including negative controls."""
import copy
import unittest

import agent_run_trace as trace
from scholarflow_api.services.agent_report_service import _audit_markdown
from scholarflow_api.services.agent_run_projection import project_run_status, execute_response_from_status


class AgentRunTraceTest(unittest.TestCase):
    def test_public_budget_matches_db_execute_and_download_without_internal_fields(self):
        for scenario in ("revision", "cancel", "fallback", "no_hit", "invalid_action"):
            with self.subTest(scenario=scenario):
                data = trace.capture(scenario)
                state = data["plan"]["bounded_agent"]
                budget = data["status"]["budget_usage"]
                self.assertEqual(set(budget), set(state["budgets"]) | {
                    "steps_executed", "model_calls", "plan_revision_count", "estimated_cost_usd", "runtime_seconds_used",
                })
                for key, value in budget.items():
                    self.assertEqual(value, state["budgets"].get(key, state.get(key)))
                if data["status"]["report_status"] == "final":
                    report = data["status"]["artifact"]["content_markdown"]
                    self.assertIn(f"工具 {budget['steps_executed']} / {budget['max_steps']}", report)
                    self.assertIn(state["stop_reason"], report)
                    for revision in data["status"]["plan_revisions"]:
                        self.assertIn(revision["revision_id"], report)

    def test_budget_requires_valid_counters_and_supports_legacy_replans(self):
        def read(state):
            status = project_run_status(
                {"id": "r", "project_id": "p", "status": "running"}, {"bounded_agent": state},
                report_status="unknown", artifact_dict=None, artifact_refs_payload=[],
            )
            self.assertEqual(status.budget_usage, execute_response_from_status(status).budget_usage)
            return status.budget_usage

        state = {"budgets": {"max_steps": 4, "max_model_calls": 3, "max_replans": 2, "max_runtime_seconds": 60},
                 "replans": 1, "model_calls": 1, "steps_executed": 2, "runtime_seconds_used": 1.25}
        self.assertEqual(read(state).plan_revision_count, 1)
        text = _audit_markdown({"bounded_agent": dict(state, runtime_seconds_used=12.34567, estimated_cost_usd=0.12)})
        self.assertIn("用时 12.34567 / 60 秒", text)
        self.assertIn("预估费用 0.12 USD", text)
        for invalid in ({}, dict(state, steps_executed=True), dict(state, runtime_seconds_used=float("nan"))):
            self.assertIsNone(read(invalid))

    def test_stable_replay_does_not_mask_a_change_of_binding_order_or_budget(self):
        expected = trace.capture("revision")
        self.assertEqual(trace.fingerprint(expected), trace.fingerprint(trace.capture("revision")))
        for field in ("order", "binding", "budget"):
            with self.subTest(field=field):
                changed = copy.deepcopy(expected)
                if field == "order":
                    changed["events"].reverse()
                elif field == "binding":
                    changed["revisions"][0]["source_tool_result_id"] = changed["events"][0]["id"]
                else:
                    changed["plan"]["bounded_agent"]["model_calls"] += 1
                self.assertNotEqual(trace.fingerprint(expected), trace.fingerprint(changed))

    def test_resume_does_not_repeat_search_or_pay_for_an_extra_decision(self):
        first = trace.capture("revision")
        resumed = trace.capture("resume_revision")
        self.assertEqual(first["queries"], resumed["queries"])
        self.assertEqual(first["observations"], resumed["observations"])
        for key in ("model_calls", "steps_executed", "plan_revision_count", "estimated_cost_usd"):
            self.assertEqual(first["plan"]["bounded_agent"][key], resumed["plan"]["bounded_agent"][key])
        self.assertEqual(resumed["job"]["attempts"], 2)
