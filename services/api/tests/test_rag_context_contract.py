from __future__ import annotations

import unittest

from scholarflow_api.rag_answer import validate_generated_claims, verify_claim_support
from scholarflow_api.rag_context import complete_quote_span, evidence_sentences, sentence_window


def _citation(text: str, paper: str = "study") -> dict[str, object]:
    return {
        "citation_id": f"{paper}:results:p.7:chunk-2",
        "project_id": "project",
        "paper_id": paper,
        "section": "results",
        "page_start": 7,
        "evidence_level": "full_text",
        "evidence_verified": True,
        "text": text,
        "hybrid_score": 0.91,
    }


def _check(statement: str, text: str) -> dict[str, object]:
    citation = _citation(text)
    return verify_claim_support(
        statement,
        [citation],
        citation_ids=[str(citation["citation_id"])],
        project_id="project",
    )


class RagContextContractTest(unittest.TestCase):
    def test_generated_claim_must_keep_context_on_both_sides(self) -> None:
        claim = "SuperNet improves accuracy on Urban100."
        for source, fragment in [
            (f"There is no evidence that {claim}", claim),
            (f"There is no evidence that\n{claim}", claim),
            (f"Only under oracle supervision, {claim}", claim),
            (f"{claim[:-1]} only when calibrated.", claim[:-1]),
            (f"Prior work claimed that {claim}", claim),
            (f"According to Lee et al. {claim}", claim),
            ("尚无证据表明方法甲能提升该数据集的准确率。", "方法甲能提升该数据集的准确率。"),
            ("只有打开增强，模型才能改善准确率。", "模型才能改善准确率。"),
            ("先前研究认为模型甲优于对照方法。", "模型甲优于对照方法。"),
            ("We report 12 percentage points on Dataset A.", "We report 12 percent"),
            (f"{claim} This result holds only when calibrated.", claim),
            (f"{claim} The improvement is limited to one domain.", claim),
            ("方案乙提高了准确率。该结论仅在低噪声场景成立。", "方案乙提高了准确率。"),
            (f"An earlier study claimed the following. {claim}", claim),
        ]:
            with self.subTest(source=source):
                self.assertNotEqual(_check(fragment, source)["status"], "supported")
                self.assertEqual(_check(source, source)["status"], "supported")

    def test_partial_ends_must_not_form_a_new_cross_sentence_claim(self) -> None:
        passage = "SuperNet improves accuracy on Urban100. Experiments used fixed seeds."
        fragment = "improves accuracy on Urban100. Experiments used"
        self.assertNotEqual(_check(fragment, passage)["status"], "supported")

    def test_short_measurement_is_not_a_bare_label_or_question(self) -> None:
        for label in ["Set14", "32.4", "Does Method B improve accuracy?", "方法甲提高了准确率吗？"]:
            with self.subTest(label=label):
                self.assertNotEqual(_check(label, label)["status"], "supported")
        self.assertEqual(_check("F1=1", "F1=1")["status"], "supported")

    def test_no_truncation_to_a_qualifying_prefix(self) -> None:
        source = ("reported " * 110) + "gain: 12%."
        self.assertEqual(len(source), 1000)
        citation = _citation(source)
        validation = validate_generated_claims(
            {"claims": [{"statement": source + " This is false.", "citation_ids": [citation["citation_id"]]}]},
            citations=[citation],
            project_id="project",
        )
        self.assertEqual(validation["used_citation_ids"], [])
        self.assertEqual(validation["rejected_claim_count"], 1)

    def test_offsets_preserve_source_spacing_and_honor_allowed_window(self) -> None:
        lead = "前言。🔍 完成观察。"
        quote = "Set5 PSNR\nis 32.4 dB."
        text = lead + quote + " " + quote
        statement = " ".join(quote.split())
        start = len(lead + quote + " ")
        self.assertEqual(complete_quote_span(statement, text, start), (start, len(text)))
        self.assertEqual(complete_quote_span(statement[:-1], text, start), (start, len(text) - 1))
        self.assertIsNone(complete_quote_span(statement, text, start, len(text) - 3))
        citation = _citation(text)
        citation.update({"_sentence_start": start, "_sentence_end": start})
        check = verify_claim_support(statement, [citation], citation_ids=[str(citation["citation_id"])])
        self.assertEqual(check["status"], "insufficient")

    def test_overlapping_chunks_cannot_create_complete_quotes_from_fragments(self) -> None:
        text = "rNet improves accuracy. PSNR is 32.4 dB. SSIM only improves"
        left, right = sentence_window(text, has_previous=True, has_next=True)
        self.assertEqual(evidence_sentences(text[left:right]), ["PSNR is 32.4 dB."])
        self.assertIsNone(complete_quote_span("rNet improves accuracy.", text, left, right))
        self.assertEqual(
            sentence_window("SSIM improves.", has_previous=True, has_next=True),
            (0, 0),
        )
        complete = "PSNR is 32.4 dB. SSIM is 0.96."
        self.assertEqual(
            sentence_window(complete, has_previous=False, has_next=True),
            (0, len(complete)),
        )

    def test_other_sentences_do_not_veto_a_complete_quote(self) -> None:
        for claim, source in [
            ("SuperNet improves accuracy.", "Ablation does not improve accuracy. SuperNet improves accuracy."),
            ("SuperNet improves accuracy.", "SuperNet improves accuracy. This dataset has no licenses."),
            ("SuperNet improves accuracy.", "SuperNet improves accuracy. This dataset does not include videos."),
            ("方案乙提高了准确率。", "方案甲无法提高准确率。方案乙提高了准确率。"),
            ("Set5 PSNR is 32.4 dB.", "Results\nSet5 PSNR is 32.4 dB. The baseline failed."),
            ("PSNR: 32 dB", "PSNR: 32 dB."),
            ("SSIM 0.91", "SSIM 0.91."),
        ]:
            with self.subTest(claim=claim):
                check = _check(claim, source)
                self.assertEqual(check["status"], "supported", check)
                self.assertEqual(check["method"], "exact_quote")

    def test_all_cited_passages_must_support_the_quote(self) -> None:
        claim = "SuperNet improves accuracy on Urban100."
        for second_text in ["Other measurements were not recorded.", f"There is no evidence that {claim}", claim]:
            with self.subTest(second=second_text):
                evidence = [_citation(claim), _citation(second_text, "second")]
                ids = [item["citation_id"] for item in evidence]
                result = validate_generated_claims(
                    {"claims": [{"statement": claim, "citation_ids": ids}]},
                    citations=evidence,
                    project_id="project",
                )
                self.assertEqual(result["used_citation_ids"], ids if second_text == claim else [])
                self.assertEqual(result["rejected_claim_count"], int(second_text != claim))

    def test_citation_id_cannot_borrow_a_different_passage(self) -> None:
        claim = "Method A outperforms Method B."
        check = verify_claim_support(
            claim, [_citation(claim)], citation_ids=["study:results:p.12:chunk-5"], project_id="project",
        )
        self.assertEqual(check["status"], "insufficient")

    def test_ambiguous_citation_id_is_not_resolved_by_list_order(self) -> None:
        claim = "Method A outperforms Method B."
        citation = _citation(claim)
        other = _citation("Method B outperforms Method A.")
        for evidence in [[citation, other], [other, citation]]:
            result = validate_generated_claims(
                {"claims": [{"statement": claim, "citation_ids": [citation["citation_id"]]}]},
                citations=evidence,
                project_id="project",
            )
            self.assertEqual(result["used_citation_ids"], [])
            self.assertEqual(result["rejected_citation_ids"], [citation["citation_id"]])
