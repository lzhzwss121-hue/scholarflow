from __future__ import annotations

import unittest

from scholarflow_api.api_helpers import build_paper_id
from scholarflow_api.rag_index import infer_paper_identifiers
from scholarflow_api.research_decisions import (
    generate_research_decisions, render_decision_json, render_gap_board_markdown,
    render_validation_markdown,
)
from test_phase3_decision_memory_contract import make_anchor_card, make_paper


LIMIT = "Our evaluation is limited to single-object scenes."


def study(source="arxiv", title="One study", quote=LIMIT, **fields):
    paper_id = build_paper_id("synthetic", source, title)
    paper = make_paper(paper_id, title, "A benchmark paper.")
    paper.update(source=source, **fields)
    card = make_anchor_card(paper_id, title, "COCO")
    card["signals"]["limitation"] = quote
    card["signals"]["signal_evidence"]["limitation"] = {
        "field": "limitation", "source": "pdf.full_text", "quote": quote,
        "section": "limitations", "page": 11, "confidence": "high", "validation_errors": [],
    }
    return paper, card


def decide(*items):
    papers, cards = zip(*items)
    bundle = generate_research_decisions({"title": "Synthetic"}, list(papers), list(cards))
    gap = next(gap for gap in bundle.gaps if gap.id.startswith("gap_group_"))
    return bundle, gap


class GapWorkIdentityTest(unittest.TestCase):
    def test_two_indexes_do_not_promote_one_study(self):
        fields = {"doi": "10.1234/same", "canonical_work_id": "doi:10.1234/same"}
        first = study(**fields)
        _, single = decide(first)
        self.assertEqual(single.support_status, "single_source")
        bundle, gap = decide(first, study("openalex", **fields))
        self.assertEqual(gap.support_status, "single_source")
        self.assertEqual(gap.kind, "engineering_gap")
        self.assertEqual(gap.work_ids, ["doi:10.1234/same"])
        self.assertEqual(gap.independent_work_count, 1)
        self.assertEqual(gap.consistency_score, 0.0)
        self.assertEqual(len(set(gap.paper_ids)), 2)
        self.assertEqual(len(gap.evidence_refs), 2)
        self.assertEqual({r["work_id"] for r in gap.evidence_refs}, set(gap.work_ids))
        self.assertEqual({r["paper_source"] for r in gap.evidence_refs}, {"arxiv", "openalex"})
        self.assertEqual(bundle.evidence_quality["paper_record_count"], 2)
        for key in ("independent_work_count", "gap_evidence_paper_count", "full_text_card_count",
                    "grounded_gap_evidence_count", "specific_gap_evidence_count"):
            self.assertEqual(bundle.evidence_quality[key], 1, key)
        self.assertIn("doi:10.1234/same", render_gap_board_markdown(bundle))
        self.assertIn('"independent_work_count": 1', render_decision_json(bundle))

    def test_only_independent_representatives_are_named_in_validation(self):
        bundle, gap = decide(
            study(doi="https://doi.org/10.1234/One"),
            study("openalex", "Another index", doi="10.1234/one"),
            study("publisher", "Independent study", doi="10.1234/two"),
        )
        self.assertEqual(gap.support_status, "corroborated")
        self.assertEqual(gap.kind, "true_gap")
        self.assertEqual(gap.independent_work_count, 2)
        self.assertEqual(len(gap.evidence_refs), 3)
        self.assertEqual(bundle.evidence_quality["independent_work_count"], 2)
        self.assertIn("Independent study", bundle.validation.idea)
        self.assertNotIn("Another index", bundle.validation.idea)
        self.assertIn("doi:10.1234/two", render_validation_markdown(bundle))

    def test_transitive_mapping_uses_even_unranked_metadata_without_voting(self):
        first = study(arxiv_id="2401.12345v1")
        second = study("openalex", "Different title", openalex_id="https://openalex.org/W123456")
        bridge = study("publisher", "Alias mapping", doi="10.1234/published",
                       openalex_id="W123456", pdf_url="https://arxiv.org/pdf/2401.12345v2.pdf")
        bridge[0]["relevance_quality"] = "weak"
        for items in ((first, second, bridge), (bridge, second, first)):
            _, gap = decide(*items)
            self.assertEqual(gap.support_status, "single_source")
            self.assertEqual(gap.work_ids, ["doi:10.1234/published"])
            self.assertEqual(len(gap.evidence_refs), 2)
            self.assertIn("arxiv:2401.12345", gap.evidence_refs[0]["aliases"])
            self.assertIn("openalex:W123456", gap.evidence_refs[0]["aliases"])

    def test_arxiv_doi_and_versions_retain_both_sides_of_a_conflict(self):
        first = study(url="https://arxiv.org/abs/2401.12345v1")
        second = study("openalex", doi="10.48550/arXiv.2401.12345", arxiv_id="2401.12345v2",
                       quote="Our evaluation is no longer limited to single-object scenes.")
        bundle, gap = decide(first, second)
        self.assertEqual(gap.support_status, "conflicted")
        self.assertTrue(gap.conflict_detected)
        self.assertEqual(gap.independent_work_count, 1)
        self.assertEqual(gap.work_ids, ["arxiv:2401.12345"])
        self.assertEqual({r["version"] for r in gap.evidence_refs}, {"v1", "v2"})
        self.assertEqual(bundle.evidence_quality["conflicted_gap_group_count"], 1)
        for ref in gap.evidence_refs:
            self.assertIn(ref["text"], render_gap_board_markdown(bundle))

    def test_conflict_survives_another_independent_source_and_dual_cards(self):
        first = study(doi="10.1234/one")
        later = study(doi="10.1234/one", quote="Our evaluation is not limited to single-object scenes.")
        first[1].update(artifact_id="card1", paper_version="v1")
        later[1].update(artifact_id="card2", paper_version="v2")
        bundle = generate_research_decisions(
            {"title": "Synthetic"}, [first[0], study("second", doi="10.1234/two")[0]],
            [later[1], first[1], study("second", doi="10.1234/two")[1]],
        )
        gap = next(gap for gap in bundle.gaps if gap.id.startswith("gap_group_"))
        self.assertEqual(gap.support_status, "conflicted")
        self.assertEqual(gap.independent_work_count, 2)
        self.assertEqual({r["artifact_id"] for r in gap.evidence_refs}, {"card1", "card2", ""})
        self.assertNotIn("true_gap", {g.kind for g in bundle.gaps})

    def test_title_key_is_not_a_work_identity_or_a_merge_rule(self):
        ids = infer_paper_identifiers(title="One study", source="arxiv", url="", pdf_url="")
        self.assertTrue(ids["canonical_work_id"].startswith("title:"))
        # Different DOIs in the same authority can distinguish two homonyms.
        _, positive = decide(study(**{**ids, "doi": "10.1234/one"}),
                             study("openalex", **{**ids, "doi": "10.1234/two"}))
        self.assertEqual(positive.support_status, "corroborated")
        self.assertEqual(positive.independent_work_count, 2)
        for a, b in (
            (study(**ids), study("openalex", **ids)),
            (study(arxiv_id="2401.12345"), study("openalex", openalex_id="W123456")),
            (study(doi="10.1234/one"), study("openalex", "Different title")),
            (study(doi="unknown"), study("openalex", "Different title", doi="10.1234/two")),
        ):
            bundle, gap = decide(a, b)
            self.assertNotEqual(gap.support_status, "corroborated")
            self.assertLess(gap.independent_work_count, 2)
            self.assertTrue(gap.identity_warnings)
            self.assertTrue(bundle.evidence_quality["identity_warnings"])
            self.assertEqual(len(gap.evidence_refs), 2)

    def test_conflicting_aliases_remain_auditable_but_cannot_vote(self):
        _, gap = decide(study(doi="10.1234/one", openalex_id="W123456"),
                        study("openalex", doi="10.1234/two", openalex_id="W123456"))
        self.assertEqual(gap.support_status, "conflicted")
        self.assertEqual(gap.independent_work_count, 0)
        self.assertTrue(gap.identity_warnings)
        self.assertIn("10.1234/one", gap.evidence_refs[0]["aliases"])
        self.assertIn("10.1234/two", gap.evidence_refs[1]["aliases"])

    def test_bad_locator_and_generic_topic_are_not_independent_support(self):
        for patch in ({"page": None}, {"section": ""}, {"page": 90}, {"availability": "invalid"}):
            second = study("publisher", "Another study", doi="10.1234/two")
            second[1]["signals"]["signal_evidence"]["limitation"].update(patch)
            _, gap = decide(study(doi="10.1234/one"), second)
            self.assertNotEqual(gap.support_status, "corroborated")
            self.assertEqual(gap.independent_work_count, 1)
        topic = "We evaluate single-object scenes."
        _, gap = decide(study(doi="10.1234/one", quote=topic),
                        study("openalex", doi="10.1234/two", quote=topic))
        self.assertNotEqual(gap.support_status, "corroborated")

    def test_same_topic_does_not_override_incompatible_consequences(self):
        bundle, _ = decide(study(doi="10.1234/one"), study(
            "openalex", doi="10.1234/two", quote="Our accuracy degrades on single-object scenes.",
        ))
        self.assertEqual(bundle.evidence_quality["corroborated_gap_group_count"], 0)
        self.assertFalse(any(g.kind == "true_gap" for g in bundle.gaps))

    def test_history_with_another_doi_is_not_reattributed_to_current_paper(self):
        old = study(doi="10.1234/current")
        old[1]["gap_source"] = {"doi": "10.1234/old", "url": "https://arxiv.org/abs/2401.12345v1"}
        bundle, gap = decide(old, study("publisher", "Other study", doi="10.1234/other"))
        self.assertNotEqual(gap.support_status, "corroborated")
        self.assertEqual(len(gap.evidence_refs), 2)
        self.assertTrue(gap.identity_warnings)
        self.assertIn("10.1234/old", gap.evidence_refs[0]["aliases"])
        self.assertEqual(bundle.evidence_quality["independent_work_count"], 1)

    def test_duplicate_excerpt_with_disjoint_namespaces_and_different_titles_is_uncertain(self):
        bundle, gap = decide(study(arxiv_id="2401.12345"),
                             study("openalex", "Revised title", openalex_id="W123456"))
        self.assertNotEqual(gap.support_status, "corroborated")
        self.assertTrue(gap.identity_warnings)
        self.assertLess(bundle.evidence_quality["independent_work_count"], 2)

    def test_later_expansion_of_an_exclusive_scope_cannot_hide_in_a_separate_group(self):
        first = study(arxiv_id="2401.12345v1")
        later = study("author", "Expanded benchmark", arxiv_id="2401.12345v2",
                      quote="Our evaluation now includes multi-object scenes.")
        outsider = study("publisher", "Another study", arxiv_id="2401.12346")
        for order in ((first, later, outsider), (outsider, later, first)):
            bundle, gap = decide(*order)
            self.assertEqual(gap.support_status, "conflicted")
            self.assertEqual(len(gap.evidence_refs), 3)
            self.assertEqual(bundle.evidence_quality["corroborated_gap_group_count"], 0)

    def test_unrelated_limitation_of_same_work_does_not_poison_other_groups(self):
        bundle, gap = decide(
            study(arxiv_id="2401.12345v1"),
            study("author", "Revised", arxiv_id="2401.12345v2",
                  quote="Our benchmark only covers English prompts."),
            study("publisher", "Another study", arxiv_id="2401.12346"),
        )
        self.assertEqual(gap.support_status, "corroborated")
        self.assertEqual(len(gap.evidence_refs), 2)
        self.assertEqual(bundle.evidence_quality["conflicted_gap_group_count"], 0)
