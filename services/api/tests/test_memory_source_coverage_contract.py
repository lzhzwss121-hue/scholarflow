from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scholarflow_api import main
from scholarflow_api.agent_core import ToolContext, ToolResult, qualify_tool_result
from scholarflow_api.api_helpers import insert_paper_candidates
from scholarflow_api.database import get_connection, init_db, utc_now
from scholarflow_api.literature import PaperCandidate
from scholarflow_api.research_memory import build_memory_payload, upsert_paper_memory_payload
from scholarflow_api.schemas import ProjectCreate, ResearchMemoryQueryRequest
from scholarflow_api.services.agent_run_service import agent_workflow_steps


TOPIC = "Our study evaluates object hallucination in complex natural scenes with visible evidence alignment."
QUESTION = "object hallucination baseline"


class MemorySourceCoverageContractTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "SCHOLARFLOW_DB_PATH": str(Path(temp) / "memory.sqlite3"),
            "SCHOLARFLOW_RAG_EMBEDDING_PROVIDER": "local",
        }))
        init_db()
        self.project = main.create_project(ProjectCreate(title="Memory boundaries", keyword="object hallucination"))

    def index(self, abstract: str, title: str = "Visual observations") -> str:
        candidate = PaperCandidate(
            title=title, year="2026", authors="Author", abstract=abstract, type="Method",
            venue="Test", source="fixture", url="", relation="", priority="High",
        )
        with get_connection() as connection:
            return insert_paper_candidates(connection, self.project.id, [candidate], utc_now())[0]

    def query(self, question: str = QUESTION):
        return main.query_project_research_memory(
            self.project.id, ResearchMemoryQueryRequest(question=question, top_k=3),
        )

    def assert_persisted(self, response, status: str) -> None:
        saved = main.get_artifact(response.artifact.id)
        payload = json.loads(saved.content_json)
        for key in ("answer", "claims", "unanswered_parts", "query_coverage", "source_chunks", "reliability_status"):
            self.assertEqual(payload[key], response.model_dump(mode="json")[key], key)
        self.assertEqual(response.query_coverage["answer_status"], status)
        self.assertEqual(response.workflow_steps[0].status, status)
        self.assertIn(f"Answer status: {status}", saved.content_markdown)
        event = next(item for item in main.get_project_timeline(self.project.id) if item.tool == "memory.answer")
        self.assertEqual(event.status, "done" if status == "complete" else status)
        self.assertEqual(event.summary, response.workflow_steps[0].summary)
        self.assertIn(f"{len(response.hits)} 篇论文记忆", event.summary)
        self.assertIn(f"{len(response.source_chunks)} 个原文片段", event.summary)

    def test_topic_only_chunk_retains_missing_baseline_without_a_claim(self) -> None:
        self.index(TOPIC)
        response = self.query()
        self.assertEqual(response.hits, [])
        self.assertEqual(len(response.source_chunks), 1)
        self.assertEqual(response.query_coverage["anchor_terms"], ["object hallucination", "baseline"])
        self.assertEqual(response.query_coverage["matched_terms"], ["object hallucination"])
        self.assertEqual(response.query_coverage["missing_terms"], ["baseline"])
        self.assertAlmostEqual(response.query_coverage["coverage"], 1/2, places=4)
        self.assertEqual(response.query_coverage["missing_facets"], ["baseline"])
        self.assertEqual(response.query_coverage["covered_facets"], [])
        self.assertEqual(response.query_coverage["facet_status"], "uncovered")
        self.assertTrue(any("`baseline`" in part for part in response.unanswered_parts))
        self.assertIn("baseline", response.answer)
        self.assertEqual(response.claims, [])
        self.assert_persisted(response, "partial")

    def test_locatable_raw_baseline_answers_without_inventing_a_memory_hit(self) -> None:
        self.index(TOPIC + " Baseline: Greedy decoding.")
        response = self.query()
        self.assertEqual(response.query_coverage["memory_hit_count"], 0)
        self.assertEqual(response.query_coverage["raw_chunk_count"], 1)
        self.assertEqual(response.query_coverage["coverage"], 1.0)
        self.assertEqual(response.query_coverage["covered_facets"], ["baseline"])
        self.assertEqual(response.query_coverage["missing_facets"], [])
        self.assertIn("Greedy decoding", response.answer)
        citation_id = response.source_chunks[0].citation_id
        self.assertEqual(response.claims[0].evidence_refs[0]["snippet_id"], citation_id)
        self.assertIn(citation_id, response.artifact.content_markdown)
        self.assertEqual(response.unanswered_parts, [])
        self.assertTrue(any("摘要证据" in warning for warning in response.warnings))
        self.assert_persisted(response, "complete")

    def test_absent_baseline_marker_is_not_a_comparison(self) -> None:
        self.index(TOPIC + " We report no baseline.")
        response = self.query()
        self.assertEqual(len(response.source_chunks), 1)
        self.assertEqual(response.query_coverage["missing_facets"], ["baseline"])
        self.assertEqual(response.claims, [])
        self.assert_persisted(response, "partial")

    def test_named_comparison_covers_the_facet_even_without_literal_anchor(self) -> None:
        self.index(TOPIC + " We compared with Greedy decoding.")
        response = self.query()
        self.assertEqual(response.query_coverage["missing_terms"], ["baseline"])
        self.assertEqual(response.query_coverage["covered_facets"], ["baseline"])
        self.assertEqual(response.unanswered_parts, [])
        self.assertIn("Greedy decoding", response.answer)
        self.assert_persisted(response, "complete")

    def test_matching_title_does_not_qualify_an_unrelated_source(self) -> None:
        self.index("Our study analyses translation between languages. Baseline: a bilingual dictionary.", QUESTION)
        response = self.query()
        self.assertFalse(response.hits or response.source_chunks or response.claims)
        self.assertEqual(response.query_coverage["coverage"], 0.0)
        self.assertNotIn("dictionary", response.answer)
        self.assert_persisted(response, "blocked")

    def test_generic_or_negative_mentions_do_not_cover_the_requested_facet(self) -> None:
        self.index(TOPIC + " Existing baselines are discussed. The baseline is not specified. 未对比任何基线。")
        response = self.query()
        self.assertEqual(response.query_coverage["coverage"], 1.0)
        self.assertEqual(response.query_coverage["missing_facets"], ["baseline"])
        self.assertFalse(response.claims)
        self.assert_persisted(response, "partial")

    def test_single_chunk_can_cover_multiple_facets_but_is_still_one_source(self) -> None:
        self.index(TOPIC + " Dataset: POPE. Metric: accuracy.")
        response = self.query("object hallucination dataset metric")
        self.assertEqual(response.query_coverage["covered_facets"], ["dataset", "metric"])
        self.assertEqual(response.query_coverage["facet_status"], "covered")
        self.assertIn("1 条可定位证据", response.answer_summary)
        self.assertEqual(len(response.claims), 2)
        self.assert_persisted(response, "complete")

    def test_memory_and_raw_sources_cover_complementary_facets_not_generated_notes(self) -> None:
        self.index(TOPIC + " Dataset: POPE.")
        # Historical records can carry source snippets without a current raw index.
        paper_id = self.index("", "Object hallucination experiments")
        with get_connection() as connection:
            upsert_paper_memory_payload(connection, build_memory_payload(
                project_id=self.project.id, direction=self.project.keyword, round_index=1,
                paper={"id": paper_id, "title": "Object hallucination experiments"},
                abstract_translation="", sections=[], weakest_assumption="", minimal_reproduction="",
                counterexample="", follow_up_idea="", why_selected="", self_read_priority=True, now=utc_now(),
                research_sight={
                    "baseline_comparison": "Baseline: GeneratedOnly",
                    "evidence_pack": {
                        "evidence_level": "abstract_only",
                        "snippets": [{
                            "id": "metric-source", "source": "metadata.abstract",
                            "text": "Object hallucination metric: accuracy.", "confidence": "medium",
                        }],
                    },
                },
            ))
        response = self.query("object hallucination dataset metric baseline")
        self.assertEqual(len(response.hits), 1)
        self.assertEqual(len(response.source_chunks), 1)
        self.assertEqual(response.query_coverage["covered_facets"], ["dataset", "metric"])
        self.assertEqual(response.query_coverage["missing_facets"], ["baseline"])
        self.assertEqual(response.query_coverage["facet_status"], "partial")
        self.assertEqual(response.query_coverage["matched_terms"], ["object hallucination", "dataset", "metric"])
        self.assertAlmostEqual(response.query_coverage["coverage"], 3/4)
        self.assertEqual({claim.facet for claim in response.claims}, {"dataset", "metric"})
        self.assertIn("accuracy", response.answer)
        self.assertIn("POPE", response.answer)
        self.assertNotIn("GeneratedOnly", response.answer)
        self.assertTrue(any("`baseline`" in item for item in response.unanswered_parts))
        self.assert_persisted(response, "partial")

    def test_bilingual_questions_deduplicate_concepts_and_keep_exclusions(self) -> None:
        self.index("本文提出一个检测物体幻觉的新方法，在自然场景中通过可见证据对齐评估物体的真实性与定位准确性。")
        self.index(TOPIC + " Evaluation on POPE.", "Second study")
        for question in ("如何检测物体幻觉？排除 POPE", "detect object hallucination 物体幻觉 excluding POPE"):
            response = self.query(question)
            self.assertEqual(response.query_coverage["matched_terms"], ["object hallucination"])
            self.assertEqual(len(response.source_chunks), 1)
            self.assertIn("物体幻觉", response.source_chunks[0].text)

    def test_no_source_is_blocked_not_queued(self) -> None:
        response = self.query()
        self.assertEqual(response.reliability_status, "no_memory")
        self.assertFalse(response.claims or response.hits or response.source_chunks)
        self.assertTrue(any("baseline" in item for item in response.unanswered_parts))
        self.assert_persisted(response, "blocked")

    def test_legacy_tool_outputs_can_still_restore_without_new_fields(self) -> None:
        legacy = {"memory_hit_count": 1, "warnings": ["Only a snippet."]}
        result = qualify_tool_result(ToolResult(tool="research_memory_query", status="success", summary="", data=legacy))
        self.assertEqual(result.status, "partial")
        steps = agent_workflow_steps({"research_memory_query": legacy}, [], utc_now())
        self.assertEqual(steps[0].status, "partial")

    def test_tool_observation_and_restored_workflow_keep_memory_and_source_counts_distinct(self) -> None:
        with get_connection() as connection:
            tools = main.build_agent_tool_registry(connection)
            for index, (suffix, expected) in enumerate(((None, "blocked"), ("", "partial"), (" Baseline: Greedy.", "complete"))):
                if suffix is not None:
                    self.index(TOPIC + suffix, f"Paper {index}")
                context = ToolContext(
                    run_id=f"memory-run-{index}", task=QUESTION, project=self.project.model_dump(), plan={},
                )
                result = qualify_tool_result(tools.run("research_memory_query", context))
                connection.commit()
                data = result.to_observation()["data"]
                self.assertEqual(data["answer_status"], expected)
                self.assertEqual(data["memory_hit_count"], 0)
                self.assertEqual(data["raw_chunk_count"] > 0, suffix is not None)
                self.assertEqual(result.status, "success" if expected == "complete" else expected)
                steps = agent_workflow_steps({"research_memory_query": data}, [], utc_now())
                self.assertEqual(steps[0].status, expected)
                self.assertIn(f"{data['raw_chunk_count']} 个原文片段", steps[0].summary)
