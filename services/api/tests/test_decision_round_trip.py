"""Persist real card artifacts, then decide from fresh SQLite connections."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from pydantic import ValidationError

from scholarflow_api import main
from scholarflow_api.agent_core import ToolContext, render_output_summary
from scholarflow_api.api_helpers import (
    fetch_project_dict, fetch_project_paper_dicts, insert_artifact_row,
    insert_paper_candidates, output_summary,
)
from scholarflow_api.database import get_connection, init_db, new_id, utc_now
from scholarflow_api.literature import PaperCandidate, rank_and_deduplicate
from scholarflow_api.repositories.agent_run_repository import insert_direction_review_paper_card
from scholarflow_api.schemas import ProjectCreate, ResearchDecisionRequest
from scholarflow_api.services.agent_run_service import (
    _restored_tool_outputs, agent_status_response_from_run, agent_workflow_steps,
)
from test_experiment_conditions import PAPER_PROTOCOL, project_conditions
from test_phase3_decision_memory_contract import make_anchor_card


def candidate(version="1", doi="10.1234/one", source="arxiv"):
    return PaperCandidate(
        title="Object Hallucination Evaluation for Visual Question Answering",
        authors="A. Researcher", year="2026", venue="CVPR", type="Benchmark",
        abstract="A visual question answering benchmark for evidence faithfulness, "
                 "visual grounding, and object hallucination in large vision-language models.",
        source=source, url=f"https://arxiv.org/abs/2601.00003v{version}",
        arxiv_id="2601.00003", doi=doi, canonical_work_id=f"doi:{doi}",
        priority="High", relation="", relevance_quality="strong",
    )


class DecisionRoundTripTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "SCHOLARFLOW_DB_PATH": str(root / "decision.sqlite3"),
            "SCHOLARFLOW_MODEL_PROVIDER": "local",
        }))
        init_db()
        self.project_id = main.create_project(ProjectCreate(title="Decision round trip")).id
        self.paper_id = self.add_card(candidate())
        self.conditions = project_conditions(anchor_paper_id=self.paper_id)

    def add_card(self, paper, limitation="Our evaluation is limited to single-object scenes."):
        now = utc_now()
        with get_connection() as db:
            paper_id = insert_paper_candidates(db, self.project_id, [paper], now)[0]
            card = make_anchor_card(paper_id, paper.title, "POPE")
            card["signals"]["limitation"] = limitation
            card["signals"]["signal_evidence"]["limitation"] = {
                "field": "limitation", "canonical_value": limitation, "raw_value": limitation,
                "source": "pdf.full_text", "section": "limitations", "page": 11,
                "quote": limitation, "confidence": "high", "validation_errors": [],
            }
            card["sections"] = [{"id": "experiment_logic", "kind": "author_report",
                                 "title": "实验逻辑", "content": PAPER_PROTOCOL}]
            artifact = insert_artifact_row(
                db, self.project_id, "study.md", "markdown", limitation,
                json.dumps({"paper": paper.to_dict(), "card": card}), "", now,
            )
            insert_direction_review_paper_card(
                db, card_id=new_id("card"), project_id=self.project_id, paper_id=paper_id,
                artifact_id=artifact["id"], sections_json=json.dumps(card["sections"]),
                weakest_assumption="", minimal_reproduction=card["minimal_reproduction"],
                research_sight_json="{}", created_at=now,
            )
            return paper_id

    def decide(self, **fields):
        return main.create_project_research_decisions(self.project_id, ResearchDecisionRequest(**fields))

    def test_duplicate_sources_remain_auditable_and_versions_cannot_overwrite(self):
        self.add_card(candidate(source="openalex"))
        first = self.decide()
        self.assertEqual(first.gaps[0].support_status, "single_source")
        self.assertEqual(first.gaps[0].independent_work_count, 1)
        self.assertEqual(len(first.gaps[0].paper_ids), 2)
        self.assertEqual(first.evidence_quality["independent_work_count"], 1)
        self.assertIn("独立", first.artifacts[0].content_markdown)
        other = self.add_card(candidate("2"), "Our evaluation is no longer limited to single-object scenes.")
        self.assertNotEqual(other, self.paper_id)
        with get_connection() as db:
            ids = insert_paper_candidates(db, self.project_id, [candidate("2"), candidate()], utc_now())
            self.assertEqual(ids, [other, self.paper_id])
            self.assertEqual(len(fetch_project_paper_dicts(db, self.project_id)), 3)
        later = self.decide()
        self.assertEqual(later.gaps[0].support_status, "conflicted")
        self.assertTrue(later.gaps[0].conflict_detected)
        self.assertEqual(later.gaps[0].independent_work_count, 1)
        self.assertEqual(len(later.gaps[0].evidence_refs), 3)
        self.assertEqual(json.loads(main.get_artifact(first.artifacts[0].id).content_json)
                         ["gaps"][0]["support_status"], "single_source")

    def test_title_is_not_an_upsert_key_or_a_version_identifier(self):
        other = candidate(doi="10.1234/other")
        other.arxiv_id = "2601.00004"
        other.url = "https://arxiv.org/abs/2601.00004v1"
        papers = [candidate(), candidate("2"), other]
        ranked = rank_and_deduplicate(papers, "visual question answering evidence faithfulness hallucination")
        self.assertEqual(len(ranked), 3)
        with get_connection() as db:
            ids = insert_paper_candidates(db, self.project_id, papers, utc_now())
            self.assertEqual(len(set(ids)), 3)
            self.assertEqual(len(fetch_project_paper_dicts(db, self.project_id)), 3)

    def test_project_input_survives_restart_reaches_agent_and_can_be_revoked(self):
        self.assertEqual(self.decide().experiment.status, "partial")
        ready = self.decide(execution_conditions=self.conditions)
        self.assertEqual(ready.experiment.status, "ready")
        self.assertEqual(ready.experiment.execution_details["seed"]["value"], "0")
        self.assertEqual(ready.experiment.execution_details["sample_size"]["paper_value"], "unknown")
        self.assertIn("8f3a2d1", ready.artifacts[2].content_markdown)
        init_db()
        self.assertEqual(main.get_project_execution_conditions(self.project_id)
                         .model_dump(exclude_defaults=True), self.conditions)
        self.assertEqual(self.decide().experiment.status, "ready")
        other = main.create_project(ProjectCreate(title="Other project"))
        self.assertEqual(main.get_project_execution_conditions(other.id).model_dump(exclude_defaults=True), {})
        with self.assertRaises(HTTPException):
            main.create_project_research_decisions(other.id, ResearchDecisionRequest(
                execution_conditions=self.conditions))
        self.assertEqual(self.decide(execution_conditions={
            "anchor_paper_id": self.paper_id, "access_status": "unavailable",
        }).experiment.status, "partial")
        with get_connection() as db:
            project = fetch_project_dict(db, self.project_id)
            # A model-supplied or stale context must not be able to re-grant access.
            result = main.build_agent_tool_registry(db).run("research_decision", ToolContext(
                run_id="isolated", project={**project, "execution_conditions": self.conditions},
                task="", plan={},
            ))
        self.assertEqual(result.data["experiment_status"], "partial")
        self.assertEqual(result.summary_metrics["independent_work_count"], 1)
        self.assertIn("code_or_api", result.data["missing_execution_fields"])
        self.assertIn("sample_size", result.data["missing_execution_fields"])
        outputs = {"research_decision": result.data}
        restored = _restored_tool_outputs({
            "steps": [{"tool": "research_decision", "status": "partial",
                       "metrics": {"tool_result_status": "partial"}}],
            "tool_outputs": json.loads(json.dumps(output_summary(outputs))),
        })
        self.assertEqual(output_summary(restored), output_summary(outputs))
        self.assertIn("sample_size", render_output_summary(restored))
        steps = agent_workflow_steps(restored, [], utc_now())
        self.assertEqual(steps[-1].status, "partial")
        self.assertIn("sample_size", str(steps[-1].warnings))
        self.assertEqual(self.decide(execution_conditions={}).experiment.status, "partial")
        self.assertEqual(main.get_project_execution_conditions(self.project_id).model_dump(exclude_defaults=True), {})
        previous = main.get_artifact(ready.artifacts[2].id)
        self.assertEqual(json.loads(previous.content_json)["experiment"]["status"], "ready")

    def test_request_cannot_store_credentials_or_grant_access_by_extra_fields(self):
        for unsafe in [
            {"api_key": "not-a-key"}, {"access_evidence": "Bearer example-fixture-only"},
            {"run_protocol": "tool --api-key fixture"}, {"provider": "https://user:pass@example.org"},
            {"compute": "sk-synthetic-for-test-only"}, {"approved": "yes"},
            {"model_version": "API_TOKEN=example"}, {"seed": "0\nSample size: 10"},
        ]:
            with self.subTest(field=list(unsafe)), self.assertRaises(ValidationError):
                ResearchDecisionRequest(execution_conditions={**self.conditions, **unsafe})
        with self.assertRaises(ValidationError):
            ResearchDecisionRequest(execution_conditions={"seed": "0"})

    def test_legacy_agent_observation_cannot_certify_readiness(self):
        old = {"research_decision": {
            "decision_status": "complete", "experiment_status": "ready", "gap_count": 2,
            "evidence_quality": {"gap_evidence_paper_count": 2},
        }}
        restored = _restored_tool_outputs({
            "steps": [{"tool": "research_decision", "status": "done"}],
            "tool_outputs": old,
        })
        steps = agent_workflow_steps(restored, [], utc_now())
        self.assertEqual([s.status for s in steps], ["partial", "partial"])
        self.assertNotEqual(restored["research_decision"]["experiment_status"], "ready")
        self.assertEqual(old["research_decision"]["experiment_status"], "ready")
        plan = {
            "steps": [{"tool": "research_decision", "status": "done", "title": "Review",
                       "detail": "", "id": "decide", "metrics": {"experiment_status": "ready"}}],
            "summary_metrics": {"experiment_status": "ready"},
            "workflow_steps": [{"step_id": "experiment-planner", "status": "complete",
                                "label": "Plan", "summary": "ready", "updated_at": utc_now()}],
            "tool_outputs": old,
        }
        run = {"id": "history", "project_id": self.project_id, "status": "completed",
               "plan_json": json.dumps(plan)}
        with get_connection() as db:
            api = agent_status_response_from_run(db, run)
        self.assertEqual(api.summary_metrics["experiment_status"], "partial")
        self.assertEqual(api.steps[0].metrics["experiment_status"], "partial")
        self.assertEqual(api.workflow_steps[0].status, "partial")
        self.assertEqual(json.loads(run["plan_json"]), plan)
