"""Regression coverage for the migration oracle, including negative controls."""
import copy
import unittest

import agent_run_trace as trace


class AgentRunTraceTest(unittest.TestCase):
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
