from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from scholarflow_api import research_memory as research_memory_module
from scholarflow_api.research_decisions import (
    collect_grounded_gap_evidence,
    generate_research_decisions,
    parse_decision_intent,
)
from scholarflow_api.research_memory import query_research_memory


def make_paper(paper_id: str, title: str, abstract: str) -> dict[str, object]:
    return {
        "id": paper_id,
        "title": title,
        "abstract": abstract,
        "type": "Benchmark",
        "source": "arxiv",
        "venue": "CVPR",
        "url": f"https://arxiv.org/abs/{paper_id}",
        "code": "unknown",
        "priority": "High",
        "relevance_quality": "strong",
    }


def make_anchor_card(paper_id: str, title: str, dataset: str) -> dict[str, object]:
    claim = "the benchmark exposes multi-object hallucination failures"
    metric = "accuracy"
    baseline = "LLaVA-1.5"

    def evidence(field: str, value: str) -> dict[str, object]:
        refs = [
            {
                "canonical_value": item.strip(),
                "raw_value": item.strip(),
                "source": "pdf.full_text",
                "section": "experiments" if field != "claim" else "results",
                "page": 7,
                "quote": f"{field.title()}: {value}",
                "confidence": "high",
                "validation_errors": [],
            }
            for item in value.split(",")
            if item.strip()
        ]
        return {
            "field": field,
            "canonical_value": value,
            "raw_value": value,
            "source": "pdf.full_text",
            "section": "experiments" if field != "claim" else "results",
            "page": 7,
            "quote": f"{field.title()}: {value}",
            "confidence": "high",
            "validation_errors": [],
            "evidence_refs": refs,
            "availability": "verified",
        }

    return {
        "paper_id": paper_id,
        "paper_title": title,
        "evidence_level": "full_text",
        "evidence_qualification": {
            "level": "full_text",
            "verified": True,
            "source_origin": "user_uploaded_pdf",
            "character_count": 5000,
            "page_count": 12,
            "section_names": ["experiments", "results"],
            "reason": "Test fixture models a successfully parsed PDF.",
        },
        "full_text": {
            "status": "extracted",
            "source": "user_uploaded_pdf",
            "character_count": 5000,
            "page_count": 12,
        },
        "minimal_reproduction": "\n".join(
            [
                f"Claim: {claim}.",
                f"Dataset: {dataset}",
                f"Metric: {metric}",
                f"Baseline: {baseline}",
            ],
        ),
        "sections_json": "Evaluation uses GPU inference and human annotation.",
        "weakest_assumption": "The benchmark reflects multi-object interactions.",
        "signals": {
            "claim": claim,
            "dataset": dataset,
            "metric": metric,
            "baseline": baseline,
            "signal_evidence": {
                "claim": evidence("claim", claim),
                "dataset": evidence("dataset", dataset),
                "metric": evidence("metric", metric),
                "baseline": evidence("baseline", baseline),
            },
        },
    }


def make_memory_record(paper_id: str, source: str, evidence_level: str) -> dict[str, object]:
    return {
        "id": f"memory_{paper_id}",
        "paper_id": paper_id,
        "project_id": "project_phase3",
        "direction": "object hallucination",
        "round_index": 1,
        "title": f"Object Hallucination Evidence {paper_id}",
        "authors": "A. Researcher",
        "year": "2026",
        "venue": "CVPR",
        "source": "arxiv",
        "url": f"https://arxiv.org/abs/{paper_id}",
        "keywords_json": json.dumps(["object hallucination", "visual grounding"]),
        "memory_text": "object hallucination evaluation and visual grounding",
        "research_sight_json": json.dumps(
            {
                "evidence_pack": {
                    "evidence_level": evidence_level,
                    "snippets": [
                        {
                            "id": f"snippet_{paper_id}",
                            "source": source,
                            "section": "results" if source == "pdf.full_text" else "abstract",
                            "page": 7 if source == "pdf.full_text" else None,
                            "text": "Object hallucination increases when visual grounding evidence conflicts.",
                            "confidence": "high" if source == "pdf.full_text" else "medium",
                        },
                    ],
                },
            },
        ),
        "self_read_priority": 1,
        "created_at": "now",
    }


class PhaseThreeDecisionMemoryContractTest(unittest.TestCase):
    def test_decision_intent_preserves_constraints_and_time_budget(self) -> None:
        intent = parse_decision_intent(
            "在 7 天内评估 multi-object hallucination，different from POPE，并且不要使用 POPE。",
            "VLM hallucination",
        )

        self.assertEqual(intent.time_budget_days, 7)
        self.assertEqual(intent.contribution_type, "evaluation")
        self.assertIn("multi-object", intent.required_terms)
        self.assertIn("pope", [term.lower() for term in intent.contrast_terms])
        self.assertIn("pope", [term.lower() for term in intent.excluded_terms])

    def test_complex_chinese_goal_keeps_research_constraints_without_action_fragments(self) -> None:
        intent = parse_decision_intent(
            (
                "在 7 天内设计一个区别于 POPE 的 multi-object hallucination 证据忠实性评估；"
                "明确不要使用 POPE，并给出可复现数据集、指标、baseline 与失败判据。"
            ),
            "VLM hallucination",
        )

        self.assertEqual(intent.time_budget_days, 7)
        self.assertEqual(intent.contribution_type, "evaluation")
        self.assertEqual([term.lower() for term in intent.contrast_terms], ["pope"])
        self.assertEqual([term.lower() for term in intent.excluded_terms], ["pope"])
        self.assertTrue({"multi-object", "证据忠实性", "数据集", "指标", "baseline", "失败判据"}.issubset(intent.required_terms))
        self.assertFalse(any("使用" in term or "天内" in term or "给出" in term for term in intent.required_terms))

    def test_experiment_anchor_must_match_goal_and_respect_exclusions(self) -> None:
        pope = make_paper("paper_pope", "POPE Object Hallucination Evaluation", "POPE benchmark.")
        multi = make_paper(
            "paper_multi",
            "Multi-Object Hallucination under Conflicting Visual Evidence",
            "A multi-object hallucination evaluation with visual grounding.",
        )
        bundle = generate_research_decisions(
            project={"title": "Goal aligned decision", "keyword": "object hallucination"},
            papers=[pope, multi],
            paper_cards=[
                make_anchor_card("paper_pope", str(pope["title"]), "POPE"),
                make_anchor_card("paper_multi", str(multi["title"]), "HallusionBench"),
            ],
            goal="7 day multi-object hallucination evaluation; do not use POPE",
        )

        self.assertEqual(bundle.experiment.status, "partial")
        self.assertEqual(bundle.experiment.anchor_paper_id, "paper_multi")
        self.assertEqual(bundle.experiment.goal_alignment["status"], "aligned")
        self.assertNotIn("50-100", bundle.experiment.resources)
        self.assertTrue(bundle.experiment.readiness_checks["code_or_api"].startswith("unknown:"))
        self.assertTrue(bundle.experiment.timeline[0].startswith("Day 1"))

    def test_supplemental_text_paper_card_cannot_become_experiment_anchor(self) -> None:
        paper = make_paper(
            "paper_supplemental",
            "User Supplied Benchmark Notes",
            "A benchmark abstract.",
        )
        card = make_anchor_card("paper_supplemental", str(paper["title"]), "POPE")
        card["evidence_level"] = "supplemental_text"
        card["evidence_qualification"] = {
            "level": "supplemental_text",
            "verified": False,
            "source_origin": "user_provided",
            "character_count": 5000,
            "page_count": 0,
            "section_names": [],
            "reason": "User text is not a verified PDF.",
        }
        card["full_text"] = {
            "status": "supplemental_text",
            "source": "user_provided",
            "character_count": 5000,
            "page_count": 0,
        }

        bundle = generate_research_decisions(
            project={"title": "Supplemental boundary", "keyword": "object hallucination"},
            papers=[paper],
            paper_cards=[card],
            goal="Evaluate object hallucination on POPE",
        )

        self.assertEqual(bundle.experiment.status, "blocked")
        self.assertEqual(bundle.experiment.anchor_paper_id, "")
        self.assertEqual(bundle.evidence_quality["full_text_card_count"], 0)
        self.assertEqual(bundle.evidence_quality["supplemental_text_card_count"], 1)

    def test_card_level_full_text_cannot_hide_abstract_only_experiment_fields(self) -> None:
        paper = make_paper(
            "paper_mixed_anchor",
            "Mixed Evidence Benchmark",
            "An abstract describing a hallucination benchmark.",
        )
        card = make_anchor_card("paper_mixed_anchor", str(paper["title"]), "POPE")
        evidence_map = card["signals"]["signal_evidence"]
        for evidence in evidence_map.values():
            evidence["source"] = "metadata.abstract"
            evidence["availability"] = "partial"
            for ref in evidence["evidence_refs"]:
                ref["source"] = "metadata.abstract"

        bundle = generate_research_decisions(
            project={"title": "Mixed evidence decision", "keyword": "object hallucination"},
            papers=[paper],
            paper_cards=[card],
            goal="Evaluate object hallucination on POPE",
        )

        self.assertEqual(bundle.experiment.status, "blocked")
        self.assertEqual(bundle.experiment.anchor_paper_id, "")
        self.assertTrue(
            any(
                "缺 claim" in suggestion and "PDF" in suggestion
                for suggestion in bundle.experiment.unblock_suggestions
            ),
        )

    def test_experiment_is_blocked_when_explicit_hard_constraints_are_missing(self) -> None:
        paper = make_paper(
            "paper_partial_anchor",
            "DAMRO Object Hallucination Evaluation",
            "A method for object hallucination evaluation with GPU inference.",
        )
        bundle = generate_research_decisions(
            project={"title": "Hard constraint decision", "keyword": "object hallucination"},
            papers=[paper],
            paper_cards=[make_anchor_card("paper_partial_anchor", str(paper["title"]), "POPE")],
            goal=(
                "在 7 天内设计一个可在单张 24GB GPU 上完成的实验，"
                "比较 attention-grounding 根因假设与 language-prior 根因假设；"
                "必须包含 POPE 或 CHAIR、强 baseline、失败样本切片和证据忠实性指标。"
            ),
        )

        self.assertEqual(bundle.experiment.status, "blocked")
        self.assertEqual(bundle.experiment.anchor_paper_id, "paper_partial_anchor")
        self.assertEqual(bundle.experiment.goal_alignment["status"], "mismatch")
        self.assertIn("24GB", bundle.experiment.goal_alignment["missing_hard_constraints"])
        self.assertIn("single GPU", bundle.experiment.goal_alignment["missing_hard_constraints"])
        self.assertIn("attention-grounding", bundle.experiment.goal_alignment["missing_hard_constraints"])
        self.assertIn("language-prior", bundle.experiment.goal_alignment["missing_hard_constraints"])
        self.assertIn("failure sample slices", bundle.experiment.goal_alignment["missing_hard_constraints"])
        self.assertIn("evidence faithfulness metric", bundle.experiment.goal_alignment["missing_hard_constraints"])
        self.assertEqual(bundle.experiment.goal_alignment["hard_constraint_checks"]["POPE / CHAIR"], "ready")
        self.assertEqual(bundle.experiment.goal_alignment["constraint_groups"][0]["operator"], "any_of")
        self.assertEqual(bundle.experiment.goal_alignment["hard_constraint_checks"]["strong baseline"], "ready")
        self.assertTrue(bundle.experiment.readiness_checks["goal_constraints"].startswith("blocked:"))
        self.assertEqual(bundle.decision_status, "partial")

    def test_experiment_cannot_be_ready_from_one_generic_goal_term(self) -> None:
        unrelated = make_paper(
            "paper_generic_baseline",
            "Generic Vision-Language Benchmark",
            "An evaluation on COCO with common vision-language models.",
        )
        bundle = generate_research_decisions(
            project={"title": "FLB reproduction", "keyword": "object hallucination"},
            papers=[unrelated],
            paper_cards=[
                {
                    **make_anchor_card(
                        "paper_generic_baseline",
                        str(unrelated["title"]),
                        "COCO",
                    ),
                    "minimal_reproduction": "\n".join(
                        [
                            "Claim: the generic benchmark improves answer accuracy.",
                            "Dataset: COCO",
                            "Metric: accuracy",
                            "Baseline: LLaVA-1.5",
                        ],
                    ),
                }
            ],
            goal=(
                "7天内复现 First Logit Boosting，"
                "在 CHAIR 上比较 VCD、ICD 与 no-op baseline"
            ),
        )

        self.assertEqual(bundle.experiment.status, "blocked")
        self.assertEqual(bundle.experiment.goal_alignment["status"], "mismatch")
        self.assertLess(
            bundle.experiment.goal_alignment["required_term_coverage"],
            bundle.experiment.goal_alignment["minimum_required_term_coverage"],
        )
        missing = {
            item.lower()
            for item in bundle.experiment.goal_alignment["missing_required_terms"]
        }
        self.assertTrue({"boosting", "chair", "icd", "logit", "no-op", "vcd"}.issubset(missing))
        self.assertIn("CHAIR", bundle.experiment.goal_alignment["missing_hard_constraints"])
        self.assertIn("VCD", bundle.experiment.goal_alignment["missing_hard_constraints"])
        self.assertIn("ICD", bundle.experiment.goal_alignment["missing_hard_constraints"])
        self.assertIn("no-op", bundle.experiment.goal_alignment["missing_hard_constraints"])

    def test_experiment_is_ready_when_all_named_goal_anchors_are_present(self) -> None:
        paper = make_paper(
            "paper_flb",
            "First Logit Boosting for Object Hallucination Mitigation",
            "A decoding-time First Logit Boosting method evaluated on CHAIR.",
        )
        paper["code"] = "https://github.com/example/flb"
        bundle = generate_research_decisions(
            project={
                "title": "FLB reproduction", "keyword": "object hallucination",
                "execution_conditions": {
                    "anchor_paper_id": "paper_flb", "access_type": "code",
                    "access_status": "verified",
                    "access_evidence": "local smoke test passed: revision 8f3a2d1",
                    "model_version": "LLaVA-1.5", "sample_size": "500", "seed": "0",
                    "run_protocol": "python evaluate.py --config flb.yaml",
                    "compute": "1x A100 40GB", "resource_budget": "8 GPU-hours",
                    "success_threshold": "accuracy >= 85%",
                    "stopping_threshold": "stop after 8 GPU-hours",
                },
            },
            papers=[paper],
            paper_cards=[
                {
                    **make_anchor_card("paper_flb", str(paper["title"]), "CHAIR"),
                    "minimal_reproduction": "\n".join(
                        [
                            "Claim: First Logit Boosting reduces object hallucination.",
                            "Dataset: CHAIR",
                            "Metric: CHAIR score",
                            "Baseline: VCD, ICD, no-op baseline",
                        ],
                    ),
                    "sections_json": "\n".join(
                        [
                            "First Logit Boosting decoding experiment on CHAIR with VCD, ICD, and no-op baseline.",
                            "Model version: LLaVA-1.5",
                            "Sample size: 500 CHAIR examples",
                            "Seed: 42",
                            "Protocol: run the released FLB evaluation command with frozen decoding parameters",
                            "Compute: 1x A100 40GB",
                            "Resource budget: 8 GPU-hours",
                            "Success threshold: CHAIRs decreases by at least 2.0 points over VCD",
                            "Stop threshold: stop after three failed seeds or 12 GPU-hours",
                        ],
                    ),
                }
            ],
            goal=(
                "7天内复现 First Logit Boosting，"
                "在 CHAIR 上比较 VCD、ICD 与 no-op baseline"
            ),
        )

        self.assertEqual(bundle.experiment.status, "ready")
        self.assertEqual(bundle.experiment.anchor_paper_id, "paper_flb")
        self.assertEqual(bundle.experiment.goal_alignment["status"], "aligned")
        self.assertEqual(bundle.experiment.goal_alignment["required_term_coverage"], 1.0)
        self.assertFalse(bundle.experiment.goal_alignment["missing_hard_constraints"])
        self.assertTrue(
            all(
                value.startswith(("ready:", "not_required:"))
                for value in bundle.experiment.readiness_checks.values()
            ),
        )

    def test_gap_evidence_uses_the_limitation_quote_and_locator(self) -> None:
        paper = make_paper("paper_grounded", "Grounded Limitation Paper", "A benchmark paper.")
        card = {
            "paper_id": "paper_grounded",
            "signals": {
                "limitation": "本论文自身局限：Our evaluation is limited to single-object scenes.",
                "signal_evidence": {
                    "limitation": {
                        "field": "limitation",
                        "canonical_value": "Our evaluation is limited to single-object scenes.",
                        "raw_value": "Our evaluation is limited to single-object scenes.",
                        "source": "pdf.full_text",
                        "section": "limitations",
                        "page": 11,
                        "quote": "Our evaluation is limited to single-object scenes.",
                        "confidence": "high",
                        "validation_errors": [],
                    },
                },
            },
            "research_sight_json": json.dumps(
                {
                    "evidence_pack": {
                        "snippets": [
                            {
                                "id": "unrelated_result",
                                "source": "pdf.full_text",
                                "section": "results",
                                "page": 7,
                                "text": "Accuracy improves by five points.",
                            },
                        ],
                    },
                },
            ),
        }

        grounded = collect_grounded_gap_evidence([paper], [card])

        self.assertEqual(len(grounded), 1)
        self.assertEqual(grounded[0]["snippet"], "Our evaluation is limited to single-object scenes.")
        self.assertEqual(grounded[0]["section"], "limitations")
        self.assertEqual(grounded[0]["page"], "11")
        self.assertNotIn("Accuracy improves", grounded[0]["snippet"])

    def test_memory_returns_summary_claims_and_unanswered_boundaries(self) -> None:
        records = [
            make_memory_record("paper_full", "pdf.full_text", "full_text"),
            make_memory_record("paper_abstract", "metadata.abstract", "abstract_only"),
        ]
        with patch.object(research_memory_module, "backfill_project_research_memory", return_value=0), patch.object(
            research_memory_module,
            "fetch_memory_records",
            return_value=records,
        ), patch.object(research_memory_module, "fetch_direction_memory_snapshot", return_value=None):
            answer = query_research_memory(
                connection=None,
                project_id="project_phase3",
                question="What evidence explains object hallucination and visual grounding failure?",
                top_k=5,
                now="2026-07-17T00:00:00Z",
            )

        self.assertEqual(answer.reliability_status, "reliable")
        self.assertIn("共同覆盖", answer.answer_summary)
        self.assertEqual(len(answer.claims), 2)
        self.assertEqual(answer.claims[0].evidence_refs[0]["page"], "7")
        self.assertTrue(any("摘要证据" in item for item in answer.unanswered_parts))
        self.assertNotIn("方向级共识。可追溯证据", answer.answer_summary)

    def test_memory_answers_requested_facets_and_marks_missing_baseline(self) -> None:
        dataset_record = make_memory_record("paper_dataset", "pdf.full_text", "full_text")
        failure_record = make_memory_record("paper_failure", "pdf.full_text", "full_text")
        dataset_sight = json.loads(str(dataset_record["research_sight_json"]))
        dataset_sight["evidence_pack"]["snippets"][0]["text"] = (
            "Object hallucination is evaluated on the POPE dataset with the accuracy metric."
        )
        dataset_record["research_sight_json"] = json.dumps(dataset_sight)
        failure_sight = json.loads(str(failure_record["research_sight_json"]))
        failure_sight["evidence_pack"]["snippets"][0]["text"] = (
            "Object hallucination failure mode: the method fails when conflicting visual evidence "
            "causes incorrect object binding."
        )
        failure_record["research_sight_json"] = json.dumps(failure_sight)

        with patch.object(research_memory_module, "backfill_project_research_memory", return_value=0), patch.object(
            research_memory_module,
            "fetch_memory_records",
            return_value=[dataset_record, failure_record],
        ), patch.object(research_memory_module, "fetch_direction_memory_snapshot", return_value=None):
            answer = query_research_memory(
                connection=None,
                project_id="project_phase3",
                question=(
                    "请只返回可定位证据：分别说明 object hallucination 的 "
                    "dataset、metric、failure mode 和 baseline，不要总结。"
                ),
                top_k=5,
                now="2026-07-17T00:00:00Z",
            )

        self.assertEqual(
            answer.query_coverage["requested_facets"],
            ["dataset", "metric", "failure_mode", "baseline"],
        )
        self.assertEqual(
            answer.query_coverage["covered_facets"],
            ["dataset", "metric", "failure_mode"],
        )
        self.assertEqual(answer.query_coverage["missing_facets"], ["baseline"])
        self.assertEqual(answer.query_coverage["facet_status"], "partial")
        self.assertEqual(
            [claim.facet for claim in answer.claims],
            ["dataset", "metric", "failure_mode"],
        )
        self.assertTrue(any("`baseline`" in item for item in answer.unanswered_parts))
        self.assertFalse(any("请只" in anchor or "可定位" in anchor for anchor in answer.query_coverage["anchor_terms"]))

    def test_memory_prefers_relevant_pdf_reference_over_earlier_abstract_reference(self) -> None:
        record = make_memory_record("paper_mixed", "metadata.abstract", "full_text")
        sight = json.loads(str(record["research_sight_json"]))
        sight["evidence_pack"]["snippets"].append(
            {
                "id": "pdf_mechanism",
                "source": "pdf.full_text",
                "section": "results",
                "page": 9,
                "text": (
                    "Object hallucination increases because conflicting visual grounding evidence "
                    "causes incorrect attribute binding."
                ),
                "confidence": "high",
            },
        )
        record["research_sight_json"] = json.dumps(sight)

        with patch.object(research_memory_module, "backfill_project_research_memory", return_value=0), patch.object(
            research_memory_module,
            "fetch_memory_records",
            return_value=[record],
        ), patch.object(research_memory_module, "fetch_direction_memory_snapshot", return_value=None):
            answer = query_research_memory(
                connection=None,
                project_id="project_phase3",
                question="Why does object hallucination increase when visual grounding evidence conflicts?",
                top_k=5,
                now="2026-07-17T00:00:00Z",
            )

        reference = answer.claims[0].evidence_refs[0]
        self.assertEqual(reference["source"], "pdf.full_text")
        self.assertEqual(reference["page"], "9")
        self.assertIn("1 条回答证据直接来自 PDF 全文", answer.answer_summary)
        self.assertFalse(any("摘要证据" in item for item in answer.unanswered_parts))

    def test_memory_query_safely_falls_back_to_the_only_saved_direction(self) -> None:
        record = make_memory_record("paper_only_direction", "pdf.full_text", "full_text")
        with patch.object(research_memory_module, "backfill_project_research_memory", return_value=0), patch.object(
            research_memory_module,
            "fetch_memory_records",
            side_effect=[[], [record]],
        ) as fetch_records, patch.object(
            research_memory_module,
            "fetch_direction_memory_snapshot",
            return_value=None,
        ) as fetch_snapshot:
            answer = query_research_memory(
                connection=None,
                project_id="project_phase3",
                question="What evidence explains object hallucination under visual grounding conflict?",
                top_k=5,
                now="2026-07-17T00:00:00Z",
                direction="stale project keyword",
            )

        self.assertEqual(answer.total_memories, 1)
        self.assertEqual(answer.reliability_status, "reliable")
        self.assertTrue(any("已安全回退到 `object hallucination`" in warning for warning in answer.warnings))
        self.assertEqual(fetch_records.call_count, 2)
        fetch_snapshot.assert_called_once_with(None, "project_phase3", "object hallucination")

    def test_memory_query_does_not_merge_multiple_directions_on_stale_filter(self) -> None:
        first = make_memory_record("paper_direction_a", "pdf.full_text", "full_text")
        second = make_memory_record("paper_direction_b", "pdf.full_text", "full_text")
        second["direction"] = "medical hallucination"
        with patch.object(research_memory_module, "backfill_project_research_memory", return_value=0), patch.object(
            research_memory_module,
            "fetch_memory_records",
            side_effect=[[], [first, second]],
        ), patch.object(
            research_memory_module,
            "fetch_direction_memory_snapshot",
            return_value=None,
        ):
            answer = query_research_memory(
                connection=None,
                project_id="project_phase3",
                question="What evidence explains object hallucination?",
                top_k=5,
                now="2026-07-17T00:00:00Z",
                direction="stale project keyword",
            )

        self.assertEqual(answer.total_memories, 0)
        self.assertEqual(answer.reliability_status, "no_memory")
        self.assertFalse(any("已安全回退" in warning for warning in answer.warnings))


if __name__ == "__main__":
    unittest.main()
