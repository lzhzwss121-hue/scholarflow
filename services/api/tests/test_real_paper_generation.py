"""Offline end-to-end tests; synthetic PDFs here never enter the development set."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scholarflow_api import real_paper_dataset as ds
from scholarflow_api.real_paper_prediction_runner import load_runtime_cases, run_real_paper_predictions
from scholarflow_api.real_paper_evaluation import evaluate_real_paper_predictions
from services.api.tests.test_real_paper_end_to_end_contract import _build_fixed_pdf


def synthetic_manifest(root: Path) -> Path:
    _, digest = _build_fixed_pdf(root / "synthetic.pdf", findings=(
        "Model A reports an error rate of 12% on Dataset A. "
        "Model A outperforms Model B on Dataset A. Model A reports an error rate of 15% on Dataset B.",
        "Model A fails on noisy images. Model A does not report latency on Dataset A.",
    ))
    manifest = root / "resources.json"
    manifest.write_text(json.dumps({
        "schema_version": "real_paper_resources.v1", "manifest_id": "synthetic",
        "resources": [{
            "paper_id": "fixture-one", "title": "Synthetic Offline Paper", "domain": "fixture",
            "arxiv_id": "2602.12345", "version": "2602.12345v1",
            "source_url": "https://arxiv.org/abs/2602.12345v1",
            "sha256": digest, "page_count": 2, "local_path": "synthetic.pdf",
        }],
    }))
    return manifest


class GenerationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = synthetic_manifest(self.root)

    def generate(self, name="generated.json"):
        out = self.root / name
        buf = io.StringIO()
        with redirect_stdout(buf):
            ds.main(["generate", "--resources", str(self.manifest), "--output", str(out)])
        return ds.load_real_paper_dataset(out), json.loads(buf.getvalue())

    def test_default_refusal_has_scope_but_no_support_anchor(self):
        dataset = ds.load_real_paper_dataset(Path("evals/real_papers/cases.development.json"))
        refusal, = [case for case in dataset.cases if not case.answerable]
        self.assertFalse(refusal.acceptable_source_anchors)
        self.assertTrue(refusal.refusal_probe_terms and refusal.evidence_locator.page)
        validated, report = ds.validate_development_sources(dataset, None)
        self.assertEqual(report["by_outcome"], {"missing_resource": 4})
        self.assertEqual(report["validated_coverage"]["independent_work_count"], 0)
        self.assertEqual(ds.coverage_report(validated)["independent_work_count"], 3)

    def test_table_mention_is_not_structured_evidence(self):
        from services.api.tests import test_real_paper_end_to_end_contract as e2e

        fixture = e2e.RealPaperEndToEndContractTest()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        case = fixture._development_case()
        case["case_types"].append("table")
        case["evidence_type"] = "table"
        rows, report = fixture._validate_development(case)
        self.assertEqual(report["validated_count"], 0)
        self.assertEqual(report["by_outcome"], {"unsupported_evidence": 1})
        self.assertEqual(rows.cases[0].development_status, "invalid")

    def test_tail_conflict_beyond_retrieval_text_budget_blocks_refusal(self):
        from services.api.tests import test_real_paper_end_to_end_contract as e2e

        fixture = e2e.RealPaperEndToEndContractTest()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        _, fixture.source_hash = _build_fixed_pdf(fixture.pdf_path, findings=(
            "Method Alpha does not report latency on Dataset Z. "
            + "The appendix describes other experiments. " * 20
            + "Method Alpha reports latency of 5 seconds on Dataset Z.",
            "The results include baselines, training, benchmarks, evaluation and experiments. " * 15,
        ))
        case = fixture._refusal_case()
        case.update(question="What latency does Method Alpha report on Dataset Z?",
                    refusal_probe_terms=["Method Alpha achieves a latency of"])
        with patch("scholarflow_api.full_text.PDF_MAX_TEXT_CHARS", 3800):
            _, report = fixture._validate_development(case)
        self.assertEqual(report["validated_count"], 0)
        self.assertIn("conflicts", str(report["case_results"][0]["errors"]))

    def test_repeatable_generated_then_validated_then_real_runner(self):
        dataset, summary = self.generate()
        self.assertEqual((dataset, summary), self.generate("again.json"))
        self.assertNotIn("synthetic.pdf", dataset.model_dump_json())
        self.assertTrue(dataset.generation.excluded)
        self.assertTrue(all(c.development_status == "generated" for c in dataset.cases))
        self.assertFalse(ds.evaluation_cases(dataset))
        self.assertGreaterEqual(len(dataset.cases), 3)
        self.assertTrue(any(c.contradiction_claims for c in dataset.cases))
        checked, result = ds.validate_development_sources(dataset, self.manifest)
        self.assertEqual(result["validated_count"], len(dataset.cases), result)
        self.assertIn("table", result["validated_coverage"]["missing_case_types"])
        refusal, = [c for c in checked.cases if not c.answerable]
        self.assertTrue(refusal.evidence_excerpt)
        self.assertEqual(refusal.acceptable_source_anchors, [])
        self.assertEqual(ds.validate_development_sources(checked, self.manifest)[0], checked)
        path = self.root / "checked.json"
        ds.write_real_paper_dataset(checked, path)
        for case in load_runtime_cases(path).cases:
            self.assertEqual(set(case.model_dump()), {
                "case_id", "project_id", "paper_id", "title", "paper_version", "source_url",
                "source_hash", "source_page_count", "question",
            })
        predictions = run_real_paper_predictions(
            cases_path=path, resources_path=self.manifest, output_path=self.root / "predictions.json",
        )
        score = evaluate_real_paper_predictions(checked, predictions)
        self.assertEqual(score["counts"]["executed_predictions"], len(checked.cases))
        self.assertEqual(score["groups"]["by_split"]["train"]["case_count"], len(checked.cases))
        # Serialized status alone is not a current source check.
        with self.assertRaisesRegex(ValueError, "source validation"):
            evaluate_real_paper_predictions(ds.load_real_paper_dataset(path), predictions)
        checked.cases[0].question = "Replacement after validation?"
        with self.assertRaisesRegex(ValueError, "source validation"):
            evaluate_real_paper_predictions(checked, predictions)

    def test_prefilled_status_and_tampered_question_are_not_an_approval(self):
        generated, _ = self.generate()
        checked, report = ds.validate_development_sources(generated, self.manifest)
        self.assertGreater(report["validated_count"], 1)
        checked.cases[0].question = "What was reported?"
        checked.cases[1].development_status = "disabled"
        _, result = ds.validate_development_sources(checked, self.manifest)
        self.assertEqual(result["by_outcome"]["disabled"], 1)
        self.assertEqual(result["by_outcome"]["invalid_label"], 1)
        self.assertEqual(result["validated_count"], len(checked.cases) - 2)
        self.assertEqual(result["candidate_coverage"]["case_count"], len(checked.cases) - 1)

    def test_generated_and_validation_outputs_must_not_overwrite_inputs(self):
        self.generate()
        cases = self.root / "generated.json"
        frozen = cases.read_bytes()
        for command in (["generate"], ["validate", "--cases", str(cases)]):
            with self.subTest(command=command), redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit):
                    ds.main([*command, "--resources", str(self.manifest), "--output", str(cases)])
                self.assertEqual(cases.read_bytes(), frozen)

    def test_split_drift_and_claimed_approval_without_resources(self):
        generated, _ = self.generate()
        checked, _ = ds.validate_development_sources(generated, self.manifest)
        path = self.root / "previous.json"
        ds.write_real_paper_dataset(checked, path)
        buf = io.StringIO()
        with redirect_stdout(buf):
            ds.main(["coverage", "--cases", str(path)])
        self.assertEqual(json.loads(buf.getvalue())["validated_count"], 0)
        for row in checked.cases:
            row.split = "test"
        _, result = ds.validate_development_sources(checked, self.manifest)
        self.assertEqual(result["validated_count"], 0)
        self.assertTrue(all("split" in str(row["errors"]) for row in result["case_results"]))

    def test_missing_bad_hash_page_count_and_empty_coverage(self):
        manifest = json.loads(self.manifest.read_text())
        for field, value, reason in [
            ("sha256", "a" * 64, "hash_mismatch"),
            ("page_count", 3, "page_count_mismatch"),
            ("local_path", "missing.pdf", "missing_resource"),
        ]:
            with self.subTest(field=field):
                data = {"resources": [dict(manifest["resources"][0], **{field: value})]}
                self.manifest.write_text(json.dumps({**manifest, **data}))
                empty, report = self.generate(field + ".json")
                self.assertFalse(empty.cases)
                self.assertEqual(empty.generation.resources[0].status, reason)
                self.assertIsNone(ds.coverage_report(empty)["refusal_ratio"])
                self.assertEqual(report["validated_count"], 0)
