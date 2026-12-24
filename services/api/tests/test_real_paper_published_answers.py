"""Adversarial changes to actual offline outputs, never to the RAG input."""
from __future__ import annotations

import unittest
from copy import deepcopy

import test_real_paper_end_to_end_contract as e2e
from test_real_paper_evaluation_contract import correct_predictions, dataset_fixture

from scholarflow_api.rag_answer import render_answer_text
from scholarflow_api.real_paper_evaluation import (
    RealPaperDataset,
    RealPaperPredictionSet,
    evaluate_real_paper_predictions,
)


def score(dataset, predictions):
    return evaluate_real_paper_predictions(
        dataset, RealPaperPredictionSet.model_validate(predictions), allow_unreviewed=True,
    )


class PublishedAnswerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Parse, index and ask the actual local service before changing any output.
        harness = e2e.RealPaperEndToEndContractTest()
        harness.setUp()
        cls.addClassCleanup(harness.tearDown)
        cls.dataset, predictions = harness._run([harness._answerable_case(), harness._refusal_case()])
        cls.original = predictions.model_dump(mode="json")

    def setUp(self):
        self.payload = deepcopy(self.original)
        self.prediction = self.payload["cases"][0]
        self.claim = self.prediction["claims"][0]

    def result(self):
        return score(self.dataset, self.payload)["cases"][0]

    def test_original_and_legacy_claim_only_records(self):
        self.assertTrue(self.result()["final_answer_correct"])
        self.prediction["runtime_metadata"]["runner_version"] = "real_paper_prediction_runner.v2"
        self.prediction["answer_kind"] = None
        self.assertTrue(self.result()["final_answer_correct"])
        legacy = score(RealPaperDataset.model_validate(dataset_fixture()), correct_predictions())
        self.assertTrue(all(case["final_answer_correct"] for case in legacy["cases"]))

    def test_modern_runner_cannot_omit_the_answer_or_downgrade_ingestion(self):
        for field in ("answer", "answer_kind", "ingestion_status"):
            with self.subTest(field=field):
                payload = deepcopy(self.original)
                record = payload["cases"][0]
                if field == "ingestion_status":
                    record["runtime_metadata"]["ingestion_status"] = "complete"
                else:
                    record.pop(field)
                self.assertFalse(score(self.dataset, payload)["cases"][0]["final_answer_correct"])

    def test_failure_in_runtime_metadata_cannot_count_as_an_abstention(self):
        for field in ("retrieval_status", "answer_status"):
            with self.subTest(field=field):
                payload = deepcopy(self.original)
                payload["cases"][1]["runtime_metadata"][field] = "failed"
                report = score(self.dataset, payload)
                self.assertEqual(report["counts"]["executed_predictions"], 1)
                self.assertEqual(report["counts"]["error_predictions"], 1)
                self.assertEqual(report["counts"]["predicted_refusals"], 0)
                self.assertIsNone(report["cases"][1]["final_answer_correct"])

    def test_v3_exact_quote_must_match_the_selected_span(self):
        self.prediction["used_citations"][0]["machine_locator"]["evidence_excerpt_hash"] = "b" * 64
        self.assertFalse(self.result()["final_answer_correct"])

    def test_runtime_no_hit_cannot_publish_an_answer(self):
        self.prediction["runtime_metadata"]["retrieval_status"] = "no_reliable_hit"
        self.assertFalse(self.result()["final_answer_correct"])

    def test_unit_denominator_uses_typed_measurements_only(self):
        report = score(self.dataset, self.payload)
        self.assertEqual(report["metric_denominators"]["answer_unit_correct"], 0)
        self.assertIsNone(report["metrics"]["answer_unit_correct"])
        for comparator, unit in (("numeric", ""), ("numeric_with_unit", "%")):
            with self.subTest(comparator=comparator):
                payload = dataset_fixture(tier="development_benchmark")
                payload["cases"][0].update(
                    gold_claim="The rate is 10%.", expected_answer="The rate is 10%.",
                    answer_expectation={"comparator": comparator, "expected_value": 10, "expected_unit": unit},
                )
                predictions = correct_predictions()
                predictions["cases"][0]["claims"][0]["statement"] = "The rate is 10%."
                result = score(RealPaperDataset.model_validate(payload), predictions)
                self.assertEqual(result["metric_denominators"]["answer_unit_correct"], 1)
                self.assertEqual(result["metrics"]["answer_unit_correct"], 1.0)
                self.assertIsNone(result["cases"][1]["answer_unit_correct"])

    def test_correct_claim_cannot_override_changed_or_empty_body(self):
        original = self.prediction["answer"]
        for body in (
            original.replace("12 percent", "99 percent"),
            original.replace("reports", "does not report"),
            original + "\nYet the error is 99 percent.",
            original + " [unknown]",
            "",
        ):
            with self.subTest(body=body):
                self.prediction["answer"] = body
                self.assertFalse(self.result()["final_answer_correct"])

    def test_each_published_claim_is_checked_in_both_orders(self):
        bad = {**self.claim, "statement": self.claim["statement"].replace("12 percent", "99 percent")}
        for claims in ([self.claim, bad], [bad, self.claim]):
            with self.subTest(first=claims[0]["statement"]):
                self.prediction["claims"] = claims
                self.prediction["answer"] = render_answer_text(claims, language="en")
                result = self.result()
                self.assertFalse(result["final_answer_correct"])
                self.assertFalse(result["answer_value_correct"])

    def test_intercepted_candidate_is_not_a_published_claim(self):
        withheld = {
            **self.claim, "status": "contradicted", "method": "rule_based", "citation_ids": ["unavailable"],
            "statement": self.claim["statement"].replace("12 percent", "99 percent"),
        }
        self.prediction["claims"].append(withheld)
        report = score(self.dataset, self.payload)
        self.assertTrue(report["cases"][0]["final_answer_correct"])
        self.assertEqual(report["cases"][0]["errors"], [])
        self.assertEqual(report["counts"]["claims"], 1)
        self.assertEqual(report["counts"]["withheld_claims"], 1)
        self.prediction["answer"] = render_answer_text(self.prediction["claims"], language="zh")
        self.assertFalse(self.result()["final_answer_correct"])

    def test_valid_citation_does_not_hide_a_second_unavailable_id(self):
        self.claim["citation_ids"].append("unknown")
        self.prediction["answer"] = render_answer_text([self.claim], language="zh")
        result = self.result()
        self.assertFalse(result["final_answer_correct"])
        self.assertFalse(result["citation_binding_correct"])
        self.assertIn("invalid_citation", " ".join(result["errors"]))

    def test_every_used_id_must_be_unique_and_bound_to_this_run(self):
        foreign = {**self.prediction["used_citations"][0], "citation_id": "foreign", "project_id": "other"}
        self.prediction["used_citations"].append(foreign)
        self.assertFalse(self.result()["final_answer_correct"])
        self.prediction["used_citations"][1] = self.prediction["used_citations"][0]
        self.assertFalse(self.result()["final_answer_correct"])
        self.prediction["used_citations"].pop()
        self.prediction["retrieved_citations"] = []
        self.assertFalse(self.result()["final_answer_correct"])

    def test_cross_project_wrong_version_and_unverified_evidence_fail_independently(self):
        for key, field, invalid in (
            ("prediction", "project_id", "another"),
            ("identity", "version", "v9"),
            ("identity", "sha256", "2" * 64),
            ("runtime", "ingestion_status", "unverified"),
            ("machine", "paper_version", "v9"),
            ("used", "project_id", "another"),
            ("used", "evidence_verified", False),
            ("used", "evidence_level", "abstract_only"),
            ("used", "section", "Limitations"),
            ("retrieved", "evidence_verified", False),
            ("claim", "evidence_level", "metadata_only"),
        ):
            with self.subTest(item=key, field=field):
                payload = deepcopy(self.original)
                item = payload["cases"][0]
                used = item["used_citations"][0]
                {
                    "prediction": item, "identity": item["source_identity"], "runtime": item["runtime_metadata"],
                    "machine": used["machine_locator"], "used": used, "claim": item["claims"][0],
                    "retrieved": item["retrieved_citations"][0],
                }[key][field] = invalid
                result = score(self.dataset, payload)["cases"][0]
                self.assertFalse(result["final_answer_correct"])
                self.assertFalse(result["citation_binding_correct"])
                self.assertTrue(result["errors"])

    def test_matching_excerpt_cannot_override_a_known_chunk_mismatch(self):
        payload = dataset_fixture()
        payload["cases"][0]["acceptable_source_anchors"][0]["evidence_excerpt_hash"] = "d" * 64
        predictions = correct_predictions()
        for kind in ("used_citations", "retrieved_citations"):
            predictions["cases"][0][kind][0]["machine_locator"]["chunk_hash"] = "b" * 64
        report = score(RealPaperDataset.model_validate(payload), predictions)
        self.assertFalse(report["cases"][0]["final_answer_correct"])
        self.assertEqual(report["metrics"]["machine_anchor_accuracy"], 0.0)

    def test_used_quote_hash_is_checked_separately_from_retrieved_chunk(self):
        case = self.dataset.cases[0]
        anchor, = case.acceptable_source_anchors
        locator = self.prediction["used_citations"][0]["machine_locator"]
        checked = anchor.model_copy(update={"evidence_excerpt_hash": locator["evidence_excerpt_hash"]})
        dataset = self.dataset.model_copy(update={
            "cases": [case.model_copy(update={"acceptable_source_anchors": [checked]}), self.dataset.cases[1]],
        })
        self.assertTrue(score(dataset, self.payload)["cases"][0]["final_answer_correct"])
        locator["evidence_excerpt_hash"] = "9" * 64
        report = score(dataset, self.payload)
        self.assertFalse(report["cases"][0]["final_answer_correct"])
        self.assertEqual(report["metrics"]["recall_at_5"], 1.0)
        self.assertEqual(report["metrics"]["machine_anchor_accuracy"], 0.0)
        # v2 had no quote checksum; its excerpt was the entire block.
        self.prediction["runtime_metadata"]["runner_version"] = "real_paper_prediction_runner.v2"
        locator["evidence_excerpt_hash"] = self.prediction["retrieved_citations"][0]["machine_locator"]["evidence_excerpt_hash"]
        self.assertTrue(score(dataset, self.payload)["cases"][0]["final_answer_correct"])

    def test_every_set_member_requires_its_own_valid_binding(self):
        payload = dataset_fixture(tier="development_benchmark")
        payload["cases"][0].update(
            gold_claim="accuracy, F1", expected_answer="accuracy, F1",
            answer_expectation={"comparator": "unordered_set", "expected_value": ["accuracy", "F1"]},
        )
        predictions = correct_predictions()
        item = predictions["cases"][0]
        item["claims"] = [{**item["claims"][0], "statement": text} for text in ("F1", "accuracy")]
        item["answer"] = render_answer_text(item["claims"], language="en")
        dataset = RealPaperDataset.model_validate(payload)
        self.assertTrue(score(dataset, predictions)["cases"][0]["final_answer_correct"])
        item["claims"][0]["citation_ids"] = []
        item["answer"] = render_answer_text(item["claims"], language="en")
        self.assertFalse(score(dataset, predictions)["cases"][0]["final_answer_correct"])
        item["claims"].pop(0)
        item["answer"] = "accuracy, F1"
        self.assertFalse(score(dataset, predictions)["cases"][0]["final_answer_correct"])

    def test_model_verdict_alone_cannot_establish_support(self):
        self.claim["method"] = "model_checked"
        self.assertFalse(self.result()["final_answer_correct"])

    def test_multiple_named_facts_require_complete_coverage_and_per_claim_binding(self):
        payload = dataset_fixture(tier="development_benchmark")
        payload["cases"][0].update(
            gold_claim="precision 80%, recall 60%", expected_answer="precision 80%, recall 60%",
            answer_expectation={
                "comparator": "required_fact_slots", "expected_unit": "%",
                "expected_value": {"precision": 80, "recall": 60},
            },
        )
        predictions = correct_predictions()
        item = predictions["cases"][0]
        item["claims"] = [{**item["claims"][0], "statement": text} for text in ("recall 60%", "precision 80%")]
        item["answer"] = render_answer_text(item["claims"], language="en")
        dataset = RealPaperDataset.model_validate(payload)
        self.assertTrue(score(dataset, predictions)["cases"][0]["final_answer_correct"])
        item["claims"][0]["citation_ids"] = []
        item["answer"] = render_answer_text(item["claims"], language="en")
        self.assertFalse(score(dataset, predictions)["cases"][0]["final_answer_correct"])
        item["claims"].pop(0)
        item["answer"] = render_answer_text(item["claims"], language="en")
        self.assertFalse(score(dataset, predictions)["cases"][0]["final_answer_correct"])

    def test_refusal_cannot_publish_an_answer(self):
        refusal = self.payload["cases"][1]
        refusal.update(refused=True, answer_kind="no_answer", answer="Dataset Z error: 5%.")
        self.assertFalse(score(self.dataset, self.payload)["cases"][1]["final_answer_correct"])

    def test_unexecuted_cases_are_not_observations(self):
        self.payload["cases"].pop()
        self.prediction.update(execution_status="error", error="execution failure")
        report = score(self.dataset, self.payload)
        self.assertEqual(report["cases"][1]["execution_status"], "missing")
        self.assertIsNone(report["cases"][1]["predicted_refusal"])
        self.assertEqual(report["counts"]["missing_predictions"], 1)
        self.assertEqual(report["counts"]["error_predictions"], 1)
        self.assertEqual(report["counts"]["executed_predictions"], 0)
        self.assertEqual(report["metric_denominators"]["final_answer_correct"], 0)
        for key in ("final_answer_correct", "answer_precision", "refusal_precision", "citation_precision"):
            self.assertIsNone(report["metrics"][key])
