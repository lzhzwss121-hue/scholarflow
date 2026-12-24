"""Exercise report states on actual fixed-PDF runs, including injected failures."""
from __future__ import annotations

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scholarflow_api import rag_benchmark
from scholarflow_api.real_paper_dataset import (
    load_real_paper_dataset,
    validate_development_sources,
    write_real_paper_dataset,
)
from scholarflow_api.real_paper_prediction_runner import run_real_paper_predictions
from services.api.tests import test_real_paper_end_to_end_contract as e2e


class RealPaperReportTest(unittest.TestCase):
    def setUp(self):
        fixture = e2e.RealPaperEndToEndContractTest()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        self.root = fixture.root
        second = fixture._development_case()
        second.update(case_id="second", question="Give the reported error rate for Dataset A under Method Alpha.")
        self.raw, self.manifest, self.predictions = fixture._write_inputs(
            [fixture._development_case(), second], development=True,
        )
        self.dataset = self.root / "validated.json"
        cases, self.validation = validate_development_sources(
            load_real_paper_dataset(self.raw), self.manifest,
        )
        self.assertEqual(self.validation["validated_count"], 2)
        write_real_paper_dataset(cases, self.dataset)

    def predict(self, **options):
        return run_real_paper_predictions(
            cases_path=self.dataset, resources_path=self.manifest,
            output_path=self.predictions, **options,
        )

    def report(self):
        return rag_benchmark.build_evaluation_report(
            {"case_count": 0, "metrics": {}},
            real_dataset_path=self.dataset,
            real_predictions_path=self.predictions,
            real_resources_available=True,
            development_validation=self.validation,
        )

    def test_missing_after_validation_blocks_all_predictions_without_refusal_credit(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["resources"][0]["local_path"] = str(self.root / "absent.pdf")
        self.manifest.write_text(json.dumps(manifest))
        self.assertTrue(all(p.execution_status == "blocked" for p in self.predict().cases))
        dev = self.report()["sections"]["development_benchmark"]
        self.assertEqual(dev["status"], "blocked")
        self.assertEqual(dev["scoring_status"], "not_run")
        self.assertEqual(dev["source_validation"], self.validation)
        self.assertEqual(dev["blocked_count"], 2)
        self.assertEqual(dev["failed_count"], 0)
        self.assertEqual(dev["refusal_count"], 0)
        self.assertEqual(dev["execution_coverage"], 0.0)
        self.assertIsNone(dev["metrics"])
        self.assertIn("missing", str(dev["cases"][0]["errors"]))

    def test_failed_execution_is_not_a_refusal(self):
        with patch("scholarflow_api.real_paper_prediction_runner.init_db", side_effect=OSError("disk failure")):
            self.predict()
        dev = self.report()["sections"]["development_benchmark"]
        self.assertEqual(dev["status"], "failed")
        self.assertEqual(dev["failed_count"], 2)
        self.assertEqual(dev["attempted_count"], 2)
        self.assertEqual(dev["executed_count"], 0)
        self.assertEqual(dev["refusal_count"], 0)
        self.assertIsNone(dev["metrics"])

    def test_one_missing_prediction_is_partial_and_preserves_scoring_denominator(self):
        predictions = self.predict(top_k=1)
        predictions.cases.pop()
        self.predictions.write_text(predictions.model_dump_json())
        report = self.report()
        dev = report["sections"]["development_benchmark"]
        self.assertEqual(dev["status"], "partial")
        self.assertEqual(dev["scoring_status"], "partial")
        self.assertEqual(dev["source_validation"], self.validation)
        self.assertEqual(dev["candidate_count"], 2)
        self.assertEqual(dev["validated_count"], 2)
        self.assertEqual(dev["executed_count"], 1)
        self.assertEqual(dev["valid_answer_count"], 1)
        self.assertEqual(dev["missing_count"], 1)
        self.assertEqual(dev["blocked_count"], 0)
        self.assertEqual(dev["execution_coverage"], 0.5)
        self.assertEqual(dev["metric_denominators"]["final_answer_correct"], 1)
        self.assertEqual(dev["metric_denominators"]["refusal_precision"], 0)
        self.assertIsNone(dev["metrics"]["refusal_precision"])
        self.assertIn("missing_prediction", rag_benchmark.render_evaluation_markdown(report))

    def test_absent_or_unreadable_prediction_file_is_explicitly_blocked(self):
        dev = self.report()["sections"]["development_benchmark"]
        self.assertEqual(dev["status"], "blocked_missing_predictions")
        self.assertEqual(dev["missing_count"], 2)
        self.predictions.write_text("invalid json")
        dev = self.report()["sections"]["development_benchmark"]
        self.assertEqual(dev["status"], "blocked_invalid_predictions")
        self.assertIsNone(dev["metrics"])
        self.assertEqual(dev["source_validation"], self.validation)

    def test_failed_revalidation_cannot_reuse_prescored_cases(self):
        self.predict()
        self.validation = {"status": "no_validated_cases", "validated_count": 0}
        dev = self.report()["sections"]["development_benchmark"]
        self.assertEqual(dev["status"], "blocked_no_validated_cases")
        self.assertEqual(dev["validated_count"], 0)
        self.assertEqual(dev["executed_count"], 0)
        self.assertIsNone(dev["metrics"])

    def test_execution_is_not_correctness_and_real_abstentions_are_not_failures(self):
        # An intentionally restrictive retrieval threshold produces real no-hit outputs.
        predictions = self.predict(top_k=1, min_score=1.0)
        self.assertTrue(all(p.refused for p in predictions.cases))
        dev = self.report()["sections"]["development_benchmark"]
        self.assertEqual(dev["status"], "complete")
        self.assertEqual(dev["scoring_status"], "complete")
        self.assertEqual(dev["refusal_count"], 2)
        self.assertEqual(dev["invalid_count"], 0)
        self.assertEqual(dev["failed_count"], 0)
        self.assertEqual(dev["valid_answer_count"], 0)
        self.assertEqual(dev["execution_coverage"], 1.0)
        self.assertEqual(dev["metrics"]["final_answer_correct"], 0.0)
        self.assertIsNone(dev["metrics"]["answer_precision"])
        self.assertEqual(dev["metric_denominators"]["answer_precision"], 0)

    def test_missing_body_is_an_invalid_output_not_a_refusal(self):
        predictions = self.predict(top_k=1)
        predictions.cases[0].answer = ""
        self.predictions.write_text(predictions.model_dump_json())
        dev = self.report()["sections"]["development_benchmark"]
        self.assertEqual(dev["status"], "partial")
        self.assertEqual(dev["scoring_status"], "complete")
        self.assertEqual(dev["execution_coverage"], 1.0)
        self.assertEqual(dev["valid_answer_count"], 1)
        self.assertEqual(dev["invalid_count"], 1)
        self.assertEqual(dev["refusal_count"], 0)
        self.assertEqual(dev["metric_denominators"]["final_answer_correct"], 2)

    def test_absent_manifest_keeps_validation_errors_and_has_no_execution_denominator(self):
        report = rag_benchmark.build_evaluation_report(
            {"case_count": 0, "metrics": {}}, real_dataset_path=self.raw,
            real_predictions_path=None, real_resources_available=False,
        )
        dev = report["sections"]["development_benchmark"]
        self.assertEqual(dev["candidate_count"], 2)
        self.assertEqual(dev["validation_coverage"], 0.0)
        self.assertIsNone(dev["execution_coverage"])
        self.assertEqual(dev["source_validation"]["status"], "blocked_missing_resources")
        self.assertEqual(len(dev["source_validation"]["case_results"]), 2)
        self.assertIn("manifest is missing", rag_benchmark.render_evaluation_markdown(report))

    def test_candidate_without_verified_source_cannot_be_hidden(self):
        raw = load_real_paper_dataset(self.raw)
        raw.cases[1].gold_claim = raw.cases[1].gold_claim.replace("12 percent", "99 percent")
        raw.cases[1].answer_expectation.expected_value = 99
        cases, self.validation = validate_development_sources(raw, self.manifest)
        write_real_paper_dataset(cases, self.dataset)
        self.predict()
        dev = self.report()["sections"]["development_benchmark"]
        self.assertEqual(dev["status"], "partial")
        self.assertEqual(dev["validated_count"], 1)
        self.assertEqual(dev["candidate_count"], 2)
        self.assertEqual(dev["validation_coverage"], 0.5)
        self.assertEqual(dev["execution_coverage"], 1.0)
        self.assertEqual(dev["scoring_status"], "complete")
        self.assertEqual(dev["source_validation"], self.validation)

    def cli(self, index):
        stdout = io.StringIO()
        argv = [
            "eval:rag", "--real-dataset", str(self.raw), "--real-resources", str(self.manifest),
            "--report-dir", str(self.root / "reports"),
        ]
        env = {
            "SCHOLARFLOW_DB_PATH": str(self.root / f"constructed-{index}.sqlite3"),
            "SCHOLARFLOW_REAL_EVAL_PREDICTIONS": "",
            "SCHOLARFLOW_RAG_EMBEDDING_PROVIDER": "local",
        }
        with patch.dict(os.environ, env), patch("sys.argv", argv), redirect_stdout(stdout):
            rag_benchmark.main()
        return json.loads(stdout.getvalue())

    def test_bad_manifest_keeps_the_constructed_report(self):
        self.manifest.write_text("{}")
        summary = self.cli(1)
        report = json.loads(Path(summary["report_json"]).read_text())
        self.assertEqual(report["sections"]["constructed_fixture"]["result"]["case_count"], 135)
        dev = report["sections"]["development_benchmark"]
        self.assertEqual(dev["status"], "blocked_invalid_resources")
        self.assertEqual(dev["candidate_count"], 2)
        self.assertEqual(dev["validated_count"], 0)
        self.assertIsNone(dev["execution_coverage"])
        self.assertIsNone(dev["metrics"])
        self.assertIn("manifest", dev["reason"])

    def test_cli_repeat_uses_independent_report_and_work_dirs(self):
        first = self.cli(1)
        original = Path(first["report_json"]).read_bytes()
        second = self.cli(2)
        self.assertNotEqual(first["report_json"], second["report_json"])
        self.assertEqual(Path(first["report_json"]).read_bytes(), original)
        for summary in (first, second):
            path = Path(summary["report_json"])
            report = json.loads(path.read_text())
            self.assertEqual(len(list((path.parent / "real-paper-run-work").rglob("*.sqlite3"))), 2)
            self.assertEqual(summary["case_count"], 135)
            dev = report["sections"]["development_benchmark"]
            self.assertEqual(dev["status"], "complete")
            self.assertEqual(dev["executed_count"], 2)
            self.assertEqual(dev["valid_answer_count"], 2)
            self.assertEqual(dev["source_validation"], self.validation)
            self.assertEqual(summary["evaluation_sections"]["development_benchmark"]["executed_count"], 2)
            # The second wording also publishes an unapproved p.2 limitations
            # sentence. Both executions count; only the first answer is correct.
            self.assertTrue(dev["cases"][0]["final_answer_correct"])
            self.assertFalse(dev["cases"][1]["final_answer_correct"])
            self.assertIn("wrong_page", str(dev["cases"][1]["errors"]))
            self.assertEqual(dev["metrics"]["final_answer_correct"], 0.5)
            self.assertEqual(dev["metric_denominators"]["final_answer_correct"], 2)
            self.assertEqual(dev["metric_denominators"]["citation_precision"], 3)
            # A real full-text block at the wrong location fails the binding,
            # not the separate test for claiming full text without having it.
            self.assertEqual(dev["metrics"]["evidence_level_false_positive_rate"], 0.0)
            self.assertEqual(set(dev["metrics"]), set(dev["metric_denominators"]))
            self.assertIn("execution_coverage", Path(summary["report_markdown"]).read_text())
