"""Candidate discovery is offline. Only the independent source checks can validate."""
from __future__ import annotations

import unittest

from scholarflow_api.rag_index import parse_located_text_blocks
from scholarflow_api.real_paper_candidates import discover_candidates
from scholarflow_api.real_paper_dataset import (
    RealPaperEvaluationCase,
    _development_label_errors,
    answer_matches_expected,
)


def case_from(candidate: dict) -> RealPaperEvaluationCase:
    data = candidate.copy()
    data.pop("rule")
    data.pop("language")
    answerable = data["answerability"] == "answerable"
    locator = dict(kind="chunk", page=data["page"], section=data["normalized_section"], value="excerpt")
    paper = dict(paper_id="offline", paper_version="v1", source_hash="a" * 64)
    return RealPaperEvaluationCase(
        **paper, **data, case_id="candidate", project_id="fixtures", title="Local fixture",
        source_url="https://example.org/v1", source_page_count=1, domain="test", split="dev",
        evidence_level="full_text", evidence_locator=locator, direct_support_found=answerable,
        contradiction_notes=[], acceptable_citations=[dict(
            **paper, citation_id="fixture", locator=locator, page=1, section="results",
        )] if answerable else [],
    )


def discover(text: str):
    return discover_candidates(parse_located_text_blocks(text))


class CandidateDiscoveryTest(unittest.TestCase):
    def check_document(self, *sentences: str):
        text = "[PDF page 1]\n[Section: results]\n" + " ".join(sentences)
        candidates, excluded = discover(text)
        self.assertEqual((candidates, excluded), discover(text))
        self.assertEqual(len(candidates), len(sentences), (candidates, excluded))
        for item in candidates:
            self.assertIn(item["evidence_excerpt"], sentences)
            self.assertNotIn(item["evidence_excerpt"], item["question"])
            case = case_from(item)
            self.assertEqual(case.development_status, "generated")
            self.assertEqual(_development_label_errors(case, text), [], item)
            for trap in case.contradiction_claims:
                self.assertNotIn(trap, text)
                self.assertFalse(answer_matches_expected(case, trap))
        return candidates

    def test_numeric_expectations_bind_conditions_and_only_swap_sourced_values(self):
        first = "Method Alpha reports an error rate of 12 percent on Dataset A."
        second = "Method Beta reports an error rate of 17 percent on Dataset C."
        items = self.check_document(first, second, "模型甲在数据集乙上的准确率为81%。")
        self.assertEqual({item["language"] for item in items}, {"zh", "en"})
        for item in items:
            self.assertEqual(item["answer_expectation"]["comparator"], "numeric_with_unit")
            self.assertIn("numeric_unit_condition", item["case_types"])
        a = next(item for item in items if item["evidence_excerpt"] == first)
        self.assertNotIn("12", a["question"])
        self.assertIn("Dataset A", a["question"])
        self.assertIn("Method Alpha", a["question"])
        self.assertEqual(a["contradiction_claims"], [first.replace("12", "17")])
        for old, wrong in (("Dataset A", "Dataset B"), ("Method Alpha", "Method Beta"), ("percent", "seconds")):
            self.assertFalse(answer_matches_expected(case_from(a), first.replace(old, wrong)))

    def test_varied_word_order_units_and_training_setup_preserve_subject(self):
        items = self.check_document(
            "ResNet is trained on ImageNet.",
            "On ImageNet, CLIP achieves 76.2% accuracy.",
            "Transformer achieves 28.4 BLEU on WMT.",
            "MambaIR achieves 32.4 dB PSNR on Set5.",
            "模型丙在数据集丁上的延迟为2毫秒。",
        )
        self.assertTrue(all(not item["contradiction_claims"] for item in items))
        self.assertIn("experiment_setup", items[0]["case_types"])
        self.assertNotIn("ImageNet", items[0]["question"])

    def test_text_facts_and_failure_conditions_are_not_generic_numbers(self):
        items = self.check_document(
            "Model Alpha uses a transformer encoder.",
            "Model Alpha outperforms Model Beta on Dataset Y.",
            "Model Gamma fails on noisy images.",
            "模型乙仅适用于自然图像。",
        )
        tags = {tag for item in items for tag in item["case_types"]}
        self.assertTrue({"body_fact", "comparison", "limitation", "counterexample"} <= tags)
        for item in items:
            self.assertEqual(item["gold_claim"], item["evidence_excerpt"])
        comparison = next(item for item in items if "comparison" in item["case_types"])
        self.assertNotIn("outperforms", comparison["question"])
        self.assertIn("Dataset Y", comparison["question"])
        self.assertEqual(comparison["contradiction_claims"], ["Model Beta outperforms Model Alpha on Dataset Y."])

    def test_refusal_requires_explicit_scoped_non_report_and_no_conflicting_result(self):
        absence = "Method Alpha does not report latency on Dataset Z."
        for item in self.check_document(absence, "模型乙未报告在数据集甲上的准确率。"):
            self.assertEqual(item["answerability"], "refusal")
            self.assertEqual(item["gold_claim"], "")
            self.assertTrue(item["refusal_probe_terms"])
            self.assertNotIn("未报告", item["question"])
            self.assertNotIn("not report", item["question"])
        conflicting = "[PDF page 1]\n" + absence + "\n[PDF page 2]\nMethod Alpha reports latency of 5 seconds on Dataset Z."
        items, reasons = discover(conflicting)
        self.assertFalse(any(item["answerability"] == "refusal" for item in items))
        self.assertTrue(reasons)

    def test_no_truncated_qualification_structured_evidence_or_speculation(self):
        for sentence in (
            "Table 2: Model A reports accuracy of 85% on Dataset B.",
            "Model A reports accuracy of 85% on Dataset B. This result is incorrect.",
            "Model A reports accuracy of 85% on Dataset B. This value is incorrect.",
            "Model A does not report latency except on Dataset B.",
            "It fails on noisy images.",
            "Model A uses neither captions nor prompts.",
            "Model A reports accuracy of 85 ms on Dataset B.",
            "Model A fails on noisy images unless retrained on Dataset C.",
            "模型甲仅适用于自然图像但这一结论被推翻。",
            "Model A outperforms Model B on Dataset Y. Model B outperforms Model A on Dataset Y.",
            "Model A may report accuracy of 85% on Dataset B.",
            "Model A does not report latency and accuracy on Dataset B.",
            "Model A reports accuracy of 85% and recall of 91% on Dataset B.",
            "Model A reports accuracy of 85% on Dataset B",
            "Model A reports accuracy of 85% on Dataset B. Model A reports accuracy of 82% on Dataset B.",
            "[Section: references]\nModel A reports accuracy of 85% on Dataset B.",
        ):
            with self.subTest(sentence=sentence):
                items, reasons = discover("[PDF page 1]\n" + sentence)
                self.assertEqual(items, [])
                self.assertTrue(reasons)
