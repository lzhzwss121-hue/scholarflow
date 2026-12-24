"""Exercise the production PDF -> retrieval -> answer -> persisted assessment path."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from scholarflow_api.database import get_connection, init_db, utc_now
from scholarflow_api.rag_answer import (
    OpenRouterRagAnswerGenerator, conflicting_claim_ids, select_query_focused_sentence,
)
from scholarflow_api.rag_focus import QuestionFocus
from scholarflow_api.schemas import ProjectCreate, RagAnswerRequest
from scholarflow_api.services.rag_service import create_project_rag_answer, get_project_rag_evaluations
from scholarflow_api.services.workflow_runtime import create_project, extract_project_paper_full_text


def research_pdf(finding: str) -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})
    })
    body = (finding + " ") * (2600 // len(finding) + 1)
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 10 Tf 14 TL 20 740 Td (Results) Tj T* ({body}) Tj ET".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class RagAnswerFocusTest(unittest.TestCase):
    gpu = "We implement all algorithms using a single graphics processor with no test-time augmentation."
    question = "Set5 的 PSNR 是多少？"
    positive = "SuperNet improves accuracy on Urban100."
    negative = "There is no evidence that SuperNet improves accuracy on Urban100."

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, {
            "SCHOLARFLOW_DB_PATH": str(Path(directory.name) / "test.sqlite3"),
            "SCHOLARFLOW_RAG_GENERATION_PROVIDER": "local",
            "SCHOLARFLOW_RAG_EMBEDDING_PROVIDER": "local",
            "SCHOLARFLOW_AUTO_FETCH_PDF": "0",
        })
        env.start()
        self.addCleanup(env.stop)
        init_db()
        self.project_id = create_project(ProjectCreate(title="Controlled answer trial")).id

    def upload(self, finding, paper_id="paper_control"):
        with get_connection() as db:
            db.execute(
                """INSERT INTO papers (
                    id, project_id, title, authors, abstract, year, type, venue, source, url,
                    pdf_url, relation, priority, code, relevance_score, relevance_quality,
                    matched_terms_json, review_required, created_at
                ) VALUES (?, ?, ?, 'A', 'Results', '2026', 'Method',
                    'Test', 'fixture', '', '', 'relevant', 'High', '', 1, 'strong', '[]', 0, ?)""",
                (paper_id, self.project_id, "Study " + paper_id, utc_now()),
            )
        result = extract_project_paper_full_text(self.project_id, paper_id, research_pdf(finding))
        self.assertTrue(result.evidence_qualification.verified)

    def ask(self, question, generated=None):
        request = RagAnswerRequest(query=question, evidence_levels=["full_text"], max_chunks_per_paper=1)
        if generated is None:
            return create_project_rag_answer(self.project_id, request)

        def model(*, citations, **kwargs):
            return {"claims": [{"statement": generated, "citation_ids": [citations[0]["citation_id"]]}]}

        with patch.dict(os.environ, {"SCHOLARFLOW_RAG_GENERATION_PROVIDER": "openrouter"}), \
                patch.object(OpenRouterRagAnswerGenerator, "generate", side_effect=model):
            return create_project_rag_answer(self.project_id, request)

    def test_short_answer_and_durable_locator(self):
        self.upload("Set5 PSNR is 32.4 dB. " + self.gpu)
        result = self.ask(self.question)
        self.assertIn("Set5 PSNR is 32.4 dB.", result.answer)
        self.assertNotIn("graphics processor", result.answer)
        citation = result.citations[0]
        span = result.claims[0].quote_spans[0]
        self.assertEqual(span.citation_id, citation.citation_id)
        self.assertEqual(citation.text[span.start:span.end], result.claims[0].statement)
        self.assertEqual(citation.page_start, 1)
        assessment = result.quality_assessment
        self.assertEqual(assessment.dimensions.correctness, "unknown")
        self.assertEqual(assessment.dimensions.coverage, 1)
        self.assertEqual(assessment.dimensions.faithfulness, 1)
        self.assertEqual(assessment.dimensions.relevance, 1)
        self.assertEqual(assessment.dimensions.traceability, 1)
        self.assertIn("chars [0, 21)", result.artifact.content_markdown)
        self.assertIn("correctness: unknown", result.artifact.content_markdown)
        self.assertEqual(get_project_rag_evaluations(self.project_id).evaluations[0].assessment, assessment)
        saved = json.loads(result.artifact.content_json)
        self.assertEqual(saved["quality_assessment"]["dimensions"], assessment.dimensions.model_dump())
        self.assertIn("32.4 dB", result.artifact.content_markdown)

    def test_topic_without_measurement_cannot_yield_a_numeric_answer(self):
        self.upload("The study discusses Set5 PSNR but provides no measurements. " + self.gpu)
        result = self.ask(self.question)
        self.assertTrue(result.citations)
        self.assertNotIn("32.4", result.answer)
        self.assertNotIn("graphics processor", result.answer)
        self.assertTrue(result.unanswered_parts)
        self.assertNotEqual(result.quality_assessment.quality_status, "strong_evidence")

    def test_positive_substring_is_not_an_answer(self):
        self.upload(self.negative)
        result = self.ask("Does SuperNet improve accuracy on Urban100?", self.positive)
        self.assertIn(self.negative, result.answer)
        self.assertNotIn("1. " + self.positive, result.answer)
        self.assertEqual(result.citation_validation.rejected_claim_count, 1)
        self.assertIn("[Audit only] " + self.positive, result.artifact.content_markdown)
        self.assertEqual([c.statement for c in result.claims if c.verification.status == "supported"], [self.negative])
        self.assertNotEqual(result.quality_assessment.quality_status, "strong_evidence")

    def test_direct_unrelated_quote_is_not_released(self):
        self.upload("Set5 PSNR is 32.4 dB. " + self.gpu)
        result = self.ask(self.question, self.gpu)
        self.assertIn("32.4 dB", result.answer)
        self.assertNotIn("graphics processor", result.answer)
        self.assertEqual(result.citation_validation.rejected_claim_count, 1)

    def test_conflicting_sources_do_not_make_a_consensus(self):
        self.upload(self.positive)
        self.upload(self.negative, "paper_conflict")
        result = self.ask("Does SuperNet improve accuracy on Urban100?")
        self.assertGreaterEqual(len(result.citations), 2)
        self.assertTrue(result.unanswered_parts)
        self.assertNotEqual(result.quality_assessment.quality_status, "strong_evidence")
        self.assertTrue(result.quality_assessment.dimensions.conflict)
        self.assertIn("## Unanswered", result.artifact.content_markdown)
        self.assertFalse(result.citation_validation.used_citation_ids)

    def test_distinguish_object_metric_and_condition(self):
        self.assertEqual(select_query_focused_sentence(
            "Urban100 x4 SSIM 是多少？",
            "Urban100 x2 SSIM is 0.92. Set14 x4 SSIM is 0.84. "
            "Urban100 x4 PSNR is 27 dB. Urban100 x4 SSIM is 0.81."
        ), "Urban100 x4 SSIM is 0.81.")

    def test_bind_measurements_locally_and_reject_non_measurements(self):
        for passage in [
            "Set5 PSNR was evaluated on 100 images.",
            "Set5 PSNR is not 32 dB.",
            "Set5 PSNR was not measured, but Set14 PSNR is 28 dB.",
            "Set5 was not included, and Set14 PSNR is 34 dB.",
            "Set5 PSNR was evaluated for 2 GPUs.",
        ]:
            with self.subTest(passage=passage):
                self.assertEqual(select_query_focused_sentence(self.question, passage), "")
        valid = "SuperNet on Set5 x4: PSNR is 32.4 dB."
        self.assertEqual(select_query_focused_sentence(
            "What PSNR does SuperNet achieve on Set5 at 4×?",
            "OtherNet on Set5 x4: PSNR is 33.4 dB. " + valid,
        ), valid)
        self.assertEqual(select_query_focused_sentence(
            "Does SuperNet improve accuracy on Urban100?", "OldNet improves accuracy on Urban100.",
        ), "")

    def test_definition_is_not_a_number_request(self):
        text = "PSNR is the peak signal-to-noise ratio."
        self.assertEqual(select_query_focused_sentence("What is PSNR?", text), text)

    def test_different_numbers_for_one_metric_within_one_chunk_are_a_conflict(self):
        self.upload("Set5 PSNR is 32.4 dB. Set5 PSNR is 29.2 dB.")
        result = self.ask(self.question)
        self.assertFalse(result.answer)
        self.assertTrue(result.quality_assessment.dimensions.conflict)
        self.assertEqual(len(result.citation_validation.conflicting_claim_ids), 2)

    def test_equivalent_numeric_spelling_is_not_an_evidence_conflict(self):
        self.upload("Set5 PSNR is 32.4 dB. Set5 PSNR is 32.40 dB.")
        result = self.ask(self.question)
        self.assertIn("32.4", result.answer)
        self.assertFalse(result.quality_assessment.dimensions.conflict)

    def test_chinese_scope_and_mixed_script_polarity(self):
        negative = "没有证据表明方法甲提高准确率。"
        self.assertEqual(select_query_focused_sentence(
            "方法甲是否提高准确率？", "方法乙提高准确率。" + negative,
        ), negative)
        claims = [
            {"id": "a", "statement": "没有证据表明SuperNet能提升准确率。"},
            {"id": "b", "statement": "SuperNet能提升准确率。"},
        ]
        self.assertEqual(conflicting_claim_ids(QuestionFocus.parse("SuperNet能提升准确率吗？"), claims), {"a", "b"})

    def test_answer_only_the_supported_metric(self):
        self.upload("Set5 PSNR is 32.4 dB. " + self.gpu)
        result = self.ask("Set5 的 PSNR 和 SSIM 分别是多少？")
        self.assertIn("32.4 dB", result.answer)
        self.assertNotIn("graphics processor", result.answer)
        self.assertIn("ssim", " ".join(result.unanswered_parts).lower())
        self.assertNotEqual(result.quality_assessment.quality_status, "strong_evidence")
        self.assertLess(result.quality_assessment.dimensions.coverage, 1)
        self.assertGreater(result.quality_assessment.dimensions.coverage, 0)
