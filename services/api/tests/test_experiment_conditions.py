from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from scholarflow_api.api_helpers import enrich_paper_card_row
from scholarflow_api.paper_card import PaperCardSection
from scholarflow_api.research_decisions import (
    extract_execution_detail,
    generate_research_decisions,
    render_decision_json,
    render_experiment_markdown,
    select_experiment_anchor,
)
from test_phase3_decision_memory_contract import make_anchor_card, make_paper


PAPER_PROTOCOL = """Provider: ExampleProvider
Model version: LLaVA-1.5
API access: not available
Sample size: unknown
Seed: 0
Protocol: python evaluate.py --config flb.yaml
Compute: 1x A100 40GB
Resource budget: 8 GPU-hours
Success threshold: accuracy >= 82%
Stop threshold: stop after 8 GPU-hours"""


def project_conditions(**changes: str) -> dict[str, str]:
    return {
        "anchor_paper_id": "paper_alpha",
        "access_type": "code",
        "access_status": "verified",
        "access_evidence": "local smoke test passed: revision 8f3a2d1",
        "model_version": "LLaVA-1.5",
        "sample_size": "500",
        "seed": "0",
        "run_protocol": "python evaluate.py --config flb.yaml",
        "compute": "1x A100 40GB",
        "resource_budget": "8 GPU-hours",
        "success_threshold": "accuracy >= 85%",
        "stopping_threshold": "stop after 8 GPU-hours",
        **changes,
    }


class ExperimentConditionsTest(unittest.TestCase):
    def setUp(self):
        self.paper = make_paper("paper_alpha", "Method Alpha", "reproducibility")
        self.card = make_anchor_card("paper_alpha", "Method Alpha", "POPE")
        self.card["sections_json"] = PAPER_PROTOCOL

    def run_decision(self, conditions=None, goal=""):
        project = {"title": "Alpha", "execution_conditions": conditions or {}}
        return generate_research_decisions(project, [self.paper], [self.card], goal)

    def test_negative_access_and_unknown_sample_are_never_ready(self):
        plan = self.run_decision().experiment
        self.assertEqual(plan.status, "partial")
        self.assertEqual(plan.execution_details["code_or_api"]["paper_status"], "unavailable")
        self.assertEqual(plan.execution_details["sample_size"]["paper_status"], "unknown")
        self.assertTrue(plan.unblock_suggestions)
        self.assertTrue(all(v["reason"] and v["remedy"] for v in plan.execution_details.values()
                            if v["status"] not in {"ready", "not_required"}))

    def test_legacy_and_restored_card_have_same_paper_configuration_not_project_rights(self):
        protocol = PAPER_PROTOCOL.replace("not available", "available").replace("unknown", "500")
        self.paper["code"] = "https://example.org/repository"
        self.card["sections_json"] = protocol
        legacy = self.run_decision().experiment
        section = PaperCardSection("experiment_logic", "7. 实验逻辑", protocol, "author_report")
        payload = {"card": {**self.card, "sections": [section.to_dict()]}}
        self.card = enrich_paper_card_row({**self.card, "artifact_content_json": json.dumps(payload)})
        anchor = select_experiment_anchor([self.paper], [self.card])
        self.assertEqual(extract_execution_detail(anchor, ["Sample size"]), "500")
        restored = self.run_decision().experiment
        self.assertEqual((legacy.status, restored.status), ("partial", "partial"))
        for key, detail in restored.execution_details.items():
            self.assertEqual(detail.get("paper_value"), legacy.execution_details[key].get("paper_value"))
        sample = restored.execution_details["sample_size"]
        self.assertEqual(sample["paper_value"], "500")
        self.assertIn("experiment_logic", sample["paper_source"])
        self.assertEqual(sample["subject"], "project")
        self.assertEqual(sample["value"], "")
        self.assertNotEqual(restored.execution_details["code_or_api"]["status"], "ready")

    def test_field_scopes_do_not_silently_collapse(self):
        self.card["sections_json"] = [
            {"id": "experiment_logic", "kind": "author_report",
             "content": "评测材料（正文）：Sample size: 300\nSeed: 1\nSeed: 3"},
            {"id": "minimal_reproduction", "kind": "proposal", "content": "Sample size: 500"},
        ]
        self.card["minimal_reproduction"] = "Sample size: 500"
        plan = self.run_decision().experiment
        self.assertEqual(plan.execution_details["sample_size"]["paper_value"], "300")
        self.assertEqual(plan.execution_details["seed"]["paper_status"], "conflict")
        self.assertNotEqual(plan.status, "ready")

    def test_verified_local_code_and_api_support_zero_seed_and_keep_provenance(self):
        for conditions in [project_conditions(), project_conditions(
            access_type="api", provider="ExampleProvider", access_evidence="API probe HTTP 200; ticket R-43",
            compute="1000 requests", resource_budget="1000 requests", stopping_threshold="stop after 1000 requests",
        )]:
            with self.subTest(access_type=conditions["access_type"]):
                bundle = self.run_decision(conditions)
                plan = bundle.experiment
                self.assertEqual(plan.status, "ready")
                self.assertEqual(plan.success_criterion, conditions["success_threshold"])
                self.assertEqual(plan.execution_details["seed"]["value"], "0")
                self.assertEqual(plan.execution_details["sample_size"]["paper_value"], "unknown")
                self.assertEqual(plan.execution_details["sample_size"]["value"], "500")
                self.assertTrue(plan.execution_details["resource_budget"]["unit"])
                self.assertEqual(plan.execution_details["dataset"]["subject"], "paper")
                self.assertEqual(plan.execution_details["seed"]["subject"], "project")
                self.assertEqual(plan.unblock_suggestions, [])
                self.assertEqual(plan.execution_details, json.loads(render_decision_json(bundle))["experiment"]["execution_details"])
                markdown = render_experiment_markdown(bundle)
                self.assertIn(conditions["access_evidence"], markdown)
                self.assertIn("not available", markdown)
                self.assertIn("项目", markdown)

    def test_missing_invalid_or_contradictory_project_input_is_partial(self):
        for key, value in [
            ("anchor_paper_id", "other_paper"), ("access_status", "unavailable"),
            ("access_evidence", "not available"), ("access_evidence", "available"),
            ("access_evidence", "https://example.org/code"), ("access_evidence", "verified"),
            ("access_evidence", "smoke test passed: revision 21; access denied"),
            ("access_evidence", "test passed: revision 21; HTTP 500"),
            ("access_evidence", "test passed: revision 21; 权限未获批准"),
            ("access_evidence", "proposed test passed: revision 21"),
            ("access_evidence", "test passed: revision 21; status unknown"),
            ("access_evidence", "API probe HTTP 200; ticket R-43"),
            ("access_evidence", "2026 pending test passed"),
            ("access_evidence", "test passed 7"),
            ("access_evidence", "代码测试通过，记录号 786 未授权"),
            ("access_evidence", "测试通过，记录号 19 无访问权限"),
            ("model_version", "latest"), ("model_version", "not verified"),
            ("sample_size", "0"), ("sample_size", "-1"), ("sample_size", "unknown"),
            ("sample_size", "1.25"), ("seed", ""), ("seed", "0 or 42"),
            ("run_protocol", "TBD"), ("run_protocol", "protocol available"),
            ("run_protocol", "python evaluate.py --seed 42"),
            ("run_protocol", "python evaluate.py --sample-size=499"),
            ("compute", "GPU"), ("compute", "1x A100 not available"), ("compute", "100 USD"),
            ("resource_budget", "-3 hours"), ("resource_budget", "8"),
            ("resource_budget", "0 requests"), ("resource_budget", "unknown"),
            ("success_threshold", "accuracy improves"), ("success_threshold", "version 2.1"),
            ("success_threshold", "BLEU >= 0.8"), ("success_threshold", "accuracy >= 130%"),
            ("success_threshold", "accuracy discussed; BLEU >= 0.8"),
            ("success_threshold", "accuracy >= 0.8 or accuracy >= 0.7"),
            ("stopping_threshold", "stop after 1 sunshine"),
            ("stopping_threshold", "stop after 1 hour or 20 GPU-hours"),
            ("stopping_threshold", "stop if needed"), ("stopping_threshold", "stop after 0 hours"),
            ("stopping_threshold", "stop after 40 GPU-hours"),
            ("stopping_threshold", "accuracy >= 86%"),
            ("stopping_threshold", "accuracy <= 85%"),
            ("stopping_threshold", "stop after 30 GPU-h"),
        ]:
            with self.subTest(key=key, value=value):
                plan = self.run_decision(project_conditions(**{key: value})).experiment
                self.assertEqual(plan.status, "partial")
                self.assertTrue(plan.unblock_suggestions)

    def test_access_requires_provider_and_explicit_result(self):
        for provider, evidence in [
            ("", "API probe HTTP 200; ticket R-43"), ("Example", "API access: 已开通"),
            ("Example", "API probe HTTP 200; ticket R-43; 已撤销"),
            ("Example", "local smoke test passed: revision 8f3a2d1"),
        ]:
            with self.subTest(provider=provider, evidence=evidence):
                plan = self.run_decision(project_conditions(
                    access_type="api", provider=provider, access_evidence=evidence,
                )).experiment
                self.assertEqual(plan.status, "partial")
                self.assertNotEqual(plan.execution_details["code_or_api"]["status"], "ready")

    def test_necessary_annotation_and_hard_constraints_cannot_be_skipped(self):
        self.card["sections_json"] = "Human annotation required."
        self.assertEqual(self.run_decision(project_conditions()).experiment.status, "partial")
        conditions = project_conditions(annotation_protocol="2 annotators independently score accuracy for 3 hours")
        self.assertEqual(self.run_decision(conditions).experiment.status, "ready")
        self.assertEqual(self.run_decision(conditions, "Must use COCO").experiment.status, "blocked")
        del self.card["signals"]["signal_evidence"]["dataset"]
        self.assertEqual(self.run_decision(conditions).experiment.status, "blocked")

    def test_authors_hardware_does_not_prove_project_can_satisfy_hard_limit(self):
        self.card["sections_json"] = "Authors used a single 24GB GPU."
        goal = "Must run on a single 24GB GPU"
        for compute in ["2x A100 40GB", "single 24GB GPU not available", ""]:
            with self.subTest(compute=compute):
                plan = self.run_decision(project_conditions(compute=compute), goal).experiment
                self.assertEqual(plan.status, "blocked")
                self.assertEqual(plan.goal_alignment["status"], "mismatch")
                self.assertIn("24GB", plan.goal_alignment["missing_hard_constraints"])
        plan = self.run_decision(project_conditions(compute="single 24GB GPU"), goal).experiment
        self.assertEqual(plan.status, "ready")

    def test_budget_cannot_exceed_recorded_project_quota(self):
        plan = self.run_decision(project_conditions(
            access_type="api", provider="ExampleProvider", access_evidence="API probe HTTP 200; ticket R-43",
            compute="100 requests", resource_budget="1000 requests",
            stopping_threshold="stop after 1000 requests",
        )).experiment
        self.assertEqual(plan.status, "partial")
        self.assertEqual(plan.execution_details["resource_budget"]["status"], "conflict")

    def test_numeric_values_are_not_http_statuses_and_adjacent_thresholds_can_be_valid(self):
        plan = self.run_decision(project_conditions(
            seed="403", sample_size="401", run_protocol="python run.py --seed 403 --sample-size 401",
            stopping_threshold="accuracy < 85%", access_evidence="代码测试通过，记录号 786",
        )).experiment
        self.assertEqual(plan.status, "ready")

    def test_same_subject_and_locator_are_required_for_each_anchor_field(self):
        for name, update in [
            ("claim", {"page": 99}), ("metric", {"paper_id": "other"}),
            ("dataset", {"quote": "This covers a different dataset."}),
            ("baseline", {"page": None}), ("claim", {"quote": ""}),
            ("dataset", {"section": ""}), ("metric", {"canonical_value": "BLEU"}),
        ]:
            with self.subTest(name=name, update=update):
                ref = self.card["signals"]["signal_evidence"][name]["evidence_refs"][0]
                with patch.dict(ref, update):
                    plan = self.run_decision(project_conditions()).experiment
                    self.assertEqual(plan.status, "blocked")
                    self.assertIn(name, " ".join(plan.unblock_suggestions))

    def test_conflicting_units_and_thresholds_do_not_pass(self):
        for budget, stop in [
            ("1 hour", "stop after 120 minutes"), ("60 GPU-minutes", "stop after 2 GPU-hours"),
            ("8 GPU-hours", "stop if accuracy >= 88%"),
        ]:
            with self.subTest(budget=budget, stop=stop):
                plan = self.run_decision(project_conditions(
                    resource_budget=budget, stopping_threshold=stop,
                )).experiment
                self.assertEqual(plan.status, "partial")
                self.assertEqual(plan.execution_details["stopping_threshold"]["status"], "conflict")


if __name__ == "__main__":
    unittest.main()
