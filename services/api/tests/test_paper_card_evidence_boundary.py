"""Generated reading aids are not primary evidence for Memory or Gap."""
from __future__ import annotations

import json
import unittest

from scholarflow_api.baseline_map import build_baseline_map
from scholarflow_api.paper_card import extract_paper_signals
from scholarflow_api.research_decisions import collect_grounded_gap_evidence
from scholarflow_api.research_memory import build_memory_payload, memory_evidence_refs
from scholarflow_api.research_sight import build_research_sight
from test_full_text_evidence_contract import with_verified_pdf


class PaperCardEvidenceBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.limitation = "Our evaluation is limited to single-channel images."
        self.paper = with_verified_pdf({
            "id": "paper_convolution",
            "title": "Convolutional reconstruction",
            "abstract": "We propose a new convolutional method for image restoration. " + self.limitation,
            "full_text": (
                "[PDF page 4]\n[Section: method]\n"
                "We propose a convolutional framework to restore image details.\n"
                "[PDF page 8]\n[Section: experiments]\n"
                "We evaluate PSNR and SSIM on Set5 and Set14."
            ),
        })
        self.signal_view = extract_paper_signals(
            self.paper["title"], self.paper["abstract"], self.paper["full_text"],
        )
        self.signals = self.signal_view.to_dict()
        self.gap_input = {
            "paper_id": self.paper["id"],
            "signals": self.signals,
            "evidence_qualification": self.paper["evidence_qualification"],
            "full_text": self.paper["full_text_provenance"],
        }
        self.proposal = {"id": "follow_up", "title": "Suggested test", "kind": "proposal",
                         "content": "Try a transformer, a new baseline and a reranking workflow."}

    def sight(self, sections, paper=None, signals=None):
        direction = "image restoration"
        return build_research_sight(
            paper or self.paper, sections, build_baseline_map(direction, [], []), direction,
            signals if signals is not None else self.signals,
        )

    def test_follow_up_does_not_change_the_reported_method_or_become_a_memory_source(self):
        direct = self.sight([])
        with_proposal = self.sight([self.proposal])
        self.assertEqual(with_proposal.solution_elegance, direct.solution_elegance)
        self.assertIn("convolutional", with_proposal.solution_elegance)
        self.assertNotIn("transformer", with_proposal.solution_elegance)
        judgment = next(j for j in with_proposal.critique_evidence if j.field == "solution_elegance")
        record = build_memory_payload(
            "project", "restoration", 1, self.paper, "", [self.proposal],
            "", "", "", self.proposal["content"], "", False, "now", with_proposal.to_dict(),
        )
        refs = memory_evidence_refs(record)
        method_ref = next(r for r in refs if r["id"] == judgment.evidence_snippet_id)
        self.assertEqual(method_ref["section"], "method")
        self.assertEqual(method_ref["page"], "4")
        self.assertIn("convolutional", method_ref["text"])
        self.assertTrue(all("transformer" not in r["text"] for r in refs))
        self.assertIn("transformer", record["sections_json"])

    def test_unqualified_or_stale_quotes_cannot_create_pdf_evidence_in_memory(self):
        for cause in ("other_paper", "wrong_page", "unqualified", "lexical_fallback", "parent_id", "ref_id"):
            with self.subTest(cause=cause):
                signals = self.signal_view.to_dict()
                paper = dict(self.paper)
                method = signals["signal_evidence"]["method"]
                if cause == "other_paper":
                    method["evidence_refs"][0]["quote"] = "We propose a transformer for another task."
                elif cause == "wrong_page":
                    method["evidence_refs"][0]["page"] = 8
                elif cause == "parent_id":
                    method["paper_id"] = "other_paper"
                elif cause == "ref_id":
                    method["evidence_refs"][0]["paper_id"] = "other_paper"
                else:
                    del paper["evidence_qualification"], paper["full_text_provenance"]
                    if cause == "lexical_fallback":
                        signals = {"method": "We propose a convolutional controller for other work."}
                sight = self.sight([], paper, signals)
                refs = memory_evidence_refs({"research_sight_json": json.dumps(sight.to_dict())})
                self.assertFalse([r for r in refs if r["source"] == "pdf.full_text"
                                  and r["id"].startswith("signal_method_")])

    def test_gap_level_comes_from_the_limitation_not_the_whole_card(self):
        self.assertEqual(self.gap_input["evidence_qualification"]["level"], "full_text")
        evidence, = collect_grounded_gap_evidence([self.paper], [self.gap_input])
        self.assertEqual(evidence["snippet"], self.limitation)
        self.assertEqual(evidence["source"], "metadata.abstract")
        self.assertEqual(evidence["evidence_level"], "abstract_only")
        self.assertFalse(evidence["verified_full_text"])

    def test_memory_preserves_a_long_qualifying_clause(self):
        report = "We show a small improvement " + "in the paired comparison " * 18 + "only for indoor images."
        paper = {"id": "paper_long", "abstract": report}
        signals = extract_paper_signals("", report)
        sight = self.sight([], paper, signals)
        refs = memory_evidence_refs({"research_sight_json": json.dumps(sight.to_dict())})
        self.assertTrue(refs)
        self.assertTrue(all(r["text"] == report for r in refs))

    def test_gap_cannot_promote_proposal_via_valid_unrelated_quote(self):
        self.signals["limitation"] = self.proposal["content"]
        self.assertFalse(collect_grounded_gap_evidence([self.paper], [self.gap_input]))

    def test_gap_rejects_original_sentence_about_previous_methods(self):
        quote = "Previous methods are limited to single-channel images."
        self.paper["abstract"] = quote
        self.signals["limitation"] = "本论文自身局限：" + quote
        ev = self.signals["signal_evidence"]["limitation"]
        ev["quote"] = ev["evidence_refs"][0]["quote"] = quote
        self.assertFalse(collect_grounded_gap_evidence([self.paper], [self.gap_input]))

    def test_gap_cannot_reuse_invalid_or_foreign_evidence(self):
        for cause in ("invalid", "other_paper", "different_field", "parent_id", "ref_id"):
            with self.subTest(cause=cause):
                signals = self.signal_view.to_dict()
                ev = signals["signal_evidence"]["limitation"]
                paper = dict(self.paper)
                if cause == "invalid":
                    ev["availability"] = "invalid"
                elif cause == "different_field":
                    ev["field"] = "prior_work_limitation"
                elif cause == "parent_id":
                    ev["paper_id"] = "other_paper"
                elif cause == "ref_id":
                    ev["evidence_refs"][0]["paper_id"] = "other_paper"
                else:
                    paper["abstract"] = "We study shape completion."
                card = {**self.gap_input, "signals": signals}
                self.assertFalse(collect_grounded_gap_evidence([paper], [card]))

    def test_legacy_translation_text_is_not_a_verified_translation_or_a_memory_source(self):
        record = build_memory_payload(
            "project", "restoration", 1, self.paper, "中文摘要翻译：We propose a new idea.",
            [], "", "", "", "", "", False, "now",
        )
        self.assertEqual(record["abstract_translation"], "")
        self.assertNotIn("中文摘要翻译", record["memory_text"])
        self.assertIn(self.paper["abstract"], record["memory_text"])
        self.assertEqual(memory_evidence_refs(record), [])

    def test_gap_keeps_an_own_pdf_limitation_and_page(self):
        body = self.paper["full_text"] + "\n[PDF page 9]\n[Section: limitations]\n" + self.limitation
        paper = with_verified_pdf({**self.paper, "abstract": "", "full_text": body})
        signals = extract_paper_signals(paper["title"], paper["abstract"], paper["full_text"])
        evidence, = collect_grounded_gap_evidence([paper], [{
            "paper_id": paper["id"], "signals": signals.to_dict(),
            "evidence_qualification": paper["evidence_qualification"], "full_text": paper["full_text_provenance"],
        }])
        self.assertTrue(evidence["verified_full_text"])
        self.assertEqual(evidence["snippet"], self.limitation)
        self.assertEqual(evidence["section"], "limitations")
        self.assertEqual(evidence["page"], "9")

        stale = signals.to_dict()
        ev = stale["signal_evidence"]["limitation"]
        ev["page"] = ev["evidence_refs"][0]["page"] = 90
        self.assertFalse(collect_grounded_gap_evidence([paper], [{
            "paper_id": paper["id"], "signals": stale,
            "evidence_qualification": paper["evidence_qualification"], "full_text": paper["full_text_provenance"],
        }]))
