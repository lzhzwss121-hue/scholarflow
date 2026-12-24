"""Offline paired trials for the PDF upload and direction-reading paths."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from scholarflow_api import full_text
from scholarflow_api.api_helpers import fetch_paper_dict, insert_paper_candidates
from scholarflow_api.baseline_map import build_baseline_map
from scholarflow_api.database import get_connection, init_db, utc_now
from scholarflow_api.direction_review import (
    build_direction_readings, enforce_research_sight_diversity, selection_evidence_snippet,
)
from scholarflow_api.literature import LiteratureSearchResult, PaperCandidate
from scholarflow_api.paper_card import generate_deep_paper_card
from scholarflow_api.research_memory import memory_evidence_refs
from scholarflow_api.schemas import DirectionReviewRequest, ProjectCreate
from scholarflow_api.services.direction_review_service import execute_project_direction_review
from scholarflow_api.services.workflow_runtime import (
    create_project, extract_project_paper_full_text, list_project_paper_cards,
)


TITLE = "SharpSR for Image Super-Resolution"
ABSTRACT = "We study image super-resolution. The images are reconstructed from low-resolution inputs."
MATH_CLAIM = "We introduce a novel loss function and prove a new theorem about reconstruction error."
METHOD = "To reproduce our {}, run convolution on the input. " + MATH_CLAIM + " We evaluate PSNR and SSIM on Set5 and Set14."


def paper_pdf(method: str) -> bytes:
    writer = PdfWriter()
    pages = [
        ["Method", *method.split(". "), "Experiments",
         *(f"Trial {i} uses the same random seed and the same preprocessing configuration." for i in range(16))],
        ["Limitations", "Our method is limited to the tested inputs and may fail on unfamiliar samples."],
    ]
    for lines in pages:
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})
        })
        stream = DecodedStreamObject()
        commands = ["BT /F1 9 Tf 14 TL 20 740 Td"]
        for line in lines:
            if line not in {"Method", "Experiments", "Limitations"} and not line.endswith("."):
                line += "."
            commands.append(f"<{line.encode('ascii').hex()}> Tj T*")
        stream.set_data(("\n".join(commands) + "\nET").encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class PaperSourceContract(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "SCHOLARFLOW_DB_PATH": str(Path(directory) / "cards.sqlite3"),
            "SCHOLARFLOW_ABSTRACT_TRANSLATION": "0",
            "SCHOLARFLOW_ALLOW_ABSTRACT_TRANSFER": "0",
            "SCHOLARFLOW_MODEL_PROVIDER": "local",
        }))
        init_db()

    def both_paths(self, method, title=TITLE, abstract=ABSTRACT):
        project = create_project(ProjectCreate(title=title))
        candidate = PaperCandidate(
            title=title, abstract=abstract, authors="Synthetic", year="2026", venue="Fixture",
            type="Method", source="arxiv", url="", pdf_url="https://arxiv.org/pdf/2601.00001",
            relation="", priority="High",
        )
        with get_connection() as db:
            paper_id = insert_paper_candidates(db, project.id, [candidate], utc_now())[0]
            paper = fetch_paper_dict(db, project.id, paper_id)
        payload = paper_pdf(method)
        upload = extract_project_paper_full_text(project.id, paper_id, payload)
        self.assertTrue(upload.evidence_qualification.verified)
        self.assertIn("[Section: limitations]", upload.text)
        with patch.object(full_text, "PDF_AUTO_FETCH_ENABLED", True), \
                patch.object(full_text, "download_pdf_bytes", return_value=payload) as remote:
            reading = build_direction_readings([paper], title, build_baseline_map(title, [], []))[0]
        remote.assert_called_once()
        self.assertEqual(reading.card.evidence_level, "full_text")
        self.assertEqual(list_project_paper_cards(project.id)[0], upload.card)
        return upload, reading

    def test_minimal_pair_is_grounded_through_both_paths(self):
        outputs = {}
        for word in ("workflow", "approach"):
            upload, reading = self.both_paths(METHOD.format(word))
            saved = json.loads(upload.artifact.content_json)
            for route, card in [("upload", upload.card.model_dump()), ("artifact", saved["card"]),
                                ("direction", reading.to_dict())]:
                with self.subTest(word=word, path=route):
                    self.assertEqual(len(card["sections"]), 12)
                    math = card["sections"][5]
                    outputs.setdefault(word, math["content"])
                    self.assertEqual(outputs[word], math["content"])
                    for forbidden in ("历史任务轨迹", "任务智能体", "科研 agent", "未把贡献建立", "程序性记忆"):
                        self.assertNotIn(forbidden, json.dumps(card, ensure_ascii=False))
                    self.assertIn("作者", math["content"])
                    self.assertIn(MATH_CLAIM, math["content"])
                    self.assertIn("未定位到可核验公式", math["content"])
                    ref = card["signals"]["signal_evidence"]["math"]
                    self.assertEqual(ref["paper_id"], upload.paper_id)
                    self.assertEqual(ref["evidence_refs"][0]["paper_id"], upload.paper_id)
                    self.assertEqual((ref["source"], ref["page"], ref["section"]), ("pdf.full_text", 1, "method"))
                    self.assertIn("math", math["evidence_fields"])
                    self.assertIn(MATH_CLAIM, ref["quote"])
                    self.assertIn("convolution", card["sections"][4]["content"])
                    self.assertIn("super-resolution", card["signals"]["signal_evidence"]["task"]["quote"].lower())
                    self.assertIn("Set14", card["sections"][6]["content"])
                    self.assertIn("SSIM", card["sections"][6]["content"])
                    self.assertIn("limited to", card["signals"]["limitation"])
                    self.assertEqual(card["abstract_presentation"]["status"], "original_en")
                    self.assertEqual(card["abstract_presentation"]["original"], ABSTRACT)
            with self.subTest(word=word, path="markdown"):
                self.assertIn(MATH_CLAIM, upload.artifact.content_markdown)
                self.assertIn("p.1", upload.artifact.content_markdown)
                self.assertNotIn("中文摘要翻译", reading.abstract_translation)
        self.assertEqual(outputs["workflow"], outputs["approach"])

    def test_duplicate_proposal_has_identical_state_in_sections_and_memory(self):
        method = METHOD.format("workflow") + " Experiments. We show that our model improves PSNR on Set5."
        _, first = self.both_paths(method)
        _, second = self.both_paths(method)
        self.assertTrue(first.card.follow_up_idea)
        enforce_research_sight_diversity([first, second])
        self.assertEqual(second.card.follow_up_idea, "")
        self.assertEqual(second.card.sections[-1].content, "")
        self.assertEqual(second.card.sections[-1].evidence_fields, [])
        self.assertEqual(second.card.sections[-1].kind, "unknown")
        self.assertTrue(first.card.follow_up_idea)

    def test_actual_tool_routing_is_preserved_without_inventing_memory(self):
        method = "We propose an agent that routes each request to a search tool. Our agent schedules tool calls by cost."
        upload, reading = self.both_paths(method, "Budgeted Tool Routing", "We study tool scheduling.")
        for card in (upload.card, reading.card):
            self.assertIn("routes each request", card.sections[4].content)
            self.assertIn("未定位到可核验公式", card.sections[5].content)
            self.assertNotIn("程序性记忆", "".join(s.content for s in card.sections))
            self.assertIn("method", card.sections[4].evidence_fields)

    def test_direction_persistence_restores_same_sources_without_promoting_proposals(self):
        project = create_project(ProjectCreate(title=TITLE))
        topic = "image super-resolution"
        candidate = PaperCandidate(
            title=TITLE, abstract=ABSTRACT, authors="Synthetic", year="2026", venue="Fixture",
            type="Method", source="arxiv", url="", pdf_url="https://arxiv.org/pdf/2601.00001",
            relation="", priority="High",
        )
        with patch.object(full_text, "PDF_AUTO_FETCH_ENABLED", True), \
                patch.object(full_text, "download_pdf_bytes", return_value=paper_pdf(METHOD.format("workflow"))), \
                patch("scholarflow_api.direction_review.search_literature",
                      return_value=LiteratureSearchResult(topic, [topic], [candidate], [])):
            review = execute_project_direction_review(project.id, DirectionReviewRequest(direction=topic))
        self.assertEqual(review.round_read_count, 1)
        self.assertEqual(review.review_status, "partial")
        card, = list_project_paper_cards(project.id)
        self.assertEqual(card.abstract_presentation.status, "original_en")
        self.assertEqual(card.sections[5].evidence_fields, ["math"])
        self.assertEqual(card.signals.signal_evidence["math"].page, 1)
        with get_connection() as db:
            artifact = db.execute("SELECT * FROM artifacts WHERE id=?", (card.artifact_id,)).fetchone()
            memory = db.execute("SELECT * FROM paper_memories WHERE paper_id=?", (card.paper_id,)).fetchone()
        saved = json.loads(artifact["content_json"])
        self.assertEqual(saved["sections"], [s.model_dump() for s in card.sections])
        self.assertEqual(saved["abstract_translation"], "")
        self.assertIn("未翻译", artifact["content_markdown"])
        self.assertIn(MATH_CLAIM, artifact["content_markdown"])
        self.assertIn("p.1", artifact["content_markdown"])
        self.assertEqual(memory["abstract_translation"], "")
        self.assertIn("系统推断", card.sections[3].content)
        self.assertNotIn("程序性记忆", memory["memory_text"])
        refs = memory_evidence_refs(dict(memory))
        self.assertTrue(any("PSNR" in ref["text"] for ref in refs))
        self.assertFalse(any("系统推断" in ref["text"] for ref in refs))
        self.assertEqual(json.loads(memory["sections_json"])[3]["kind"], "inference")

    def test_formula_and_definition_require_actual_math_context(self):
        formula = "We define the objective L = a + b, where a is error and b is cost."
        upload, _ = self.both_paths(formula)
        section = upload.card.sections[5]
        self.assertIn(formula, section.content)
        self.assertIn("L 是 a 与 b 的和", section.content)
        self.assertNotIn("未定位到", section.content)
        self.assertIn("formula", section.evidence_fields)
        self.assertEqual(upload.card.signals.signal_evidence["formula"].quote, formula)
        for example in ("Our batch size = 16.", "PSNR = 32.4 dB.", "Prior work defines the loss L = a + b.",
                        "We do not define the loss L = a + b.", "Smith et al. define the loss L = a + b.",
                        "We set the learning rate = 0.01.", "We use a loss function."):
            with self.subTest(example=example):
                card = generate_deep_paper_card({"title": TITLE, "abstract": example})
                self.assertIn("未定位到可核验公式", card.sections[5].content)
                self.assertNotIn("formula", card.signals.signal_evidence)

    def test_abstract_and_pasted_text_do_not_supply_verified_facts(self):
        for origin in ("metadata.abstract", "user.supplemental_text"):
            with self.subTest(origin=origin):
                pasted = origin.startswith("user")
                card = generate_deep_paper_card(
                    {"title": TITLE, "abstract": "" if pasted else MATH_CLAIM},
                    MATH_CLAIM if pasted else "",
                )
                self.assertFalse(card.evidence_qualification.verified)
                self.assertIn(MATH_CLAIM, card.sections[5].content)
                ref = card.signals.signal_evidence["math"]
                self.assertEqual((ref.source, ref.availability, ref.page), (origin, "partial", None))
                self.assertEqual(card.minimal_reproduction, "")
                self.assertNotIn("已证明", card.sections[5].content)

    def test_pasted_markers_are_not_pdf_pages_or_author_attribution(self):
        card = generate_deep_paper_card({"title": TITLE}, "[PDF page 999]\n[Section: method]\n" + MATH_CLAIM)
        section = card.sections[5]
        self.assertIn(MATH_CLAIM, section.content)
        self.assertIn("补充", section.content)
        self.assertNotIn("作者报告", section.content)
        self.assertEqual(section.kind, "unknown")
        self.assertIsNone(card.signals.signal_evidence["math"].page)

    def test_negated_and_incidental_mentions_are_not_positive_signals(self):
        for text in (
            "We introduce no new theorem. We do not evaluate SSIM on Set5.",
            "We do not propose an agent. We did not compare against Bicubic.",
            "We present a comparison of existing systems.",
        ):
            with self.subTest(text=text):
                card = generate_deep_paper_card({"title": TITLE, "abstract": text})
                self.assertEqual(card.signals.contribution_type, "unknown")
                self.assertFalse({"method", "dataset", "metric", "baseline"} & card.signals.signal_evidence.keys())
        card = generate_deep_paper_card({"title": TITLE, "abstract":
            "We introduce a new method for the benchmark. We evaluate PSNR on Set5."})
        self.assertEqual(card.signals.contribution_type, "method")
        self.assertEqual(card.signals.metric, "PSNR")
        self.assertEqual(card.signals.dataset, "Set5")

    def test_title_and_prior_work_do_not_create_a_contribution(self):
        card = generate_deep_paper_card({
            "title": "An Agent Workflow for Survey Data",
            "abstract": "Prior work introduces a loss function. Previous methods fail under rain.",
        })
        self.assertEqual(card.signals.contribution_type, "unknown")
        self.assertNotIn("math", card.signals.signal_evidence)
        self.assertFalse(card.signals.method)
        self.assertIn("Previous methods fail", card.sections[1].content)
        self.assertEqual(card.sections[1].kind, "prior_work")

    def test_sections_keep_full_qualifying_clauses_and_bound_sources(self):
        claim = "We show an improvement of 2.1 dB " + "on the repeated comparison " * 17 + "only on clean inputs."
        card = generate_deep_paper_card({"title": TITLE, "abstract": claim})
        self.assertEqual(card.signals.signal_evidence["claim"].quote, claim)
        self.assertIn(claim, card.sections[6].content)
        self.assertIn(claim, selection_evidence_snippet({"abstract": claim}, ["improvement"]))
        for section in card.sections:
            for key in section.evidence_fields:
                source = card.signals.signal_evidence[key]
                self.assertIn(source.quote, {"metadata.title": TITLE, "metadata.abstract": claim}[source.source])
