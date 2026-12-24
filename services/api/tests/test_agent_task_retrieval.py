"""The fixture replaces HTTP only: ranking, registry, cards, memory and snapshots are real."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from scholarflow_api import literature, main
from scholarflow_api.agent_core import ToolContext, qualify_tool_result
from scholarflow_api.api_helpers import output_summary
from scholarflow_api.database import get_connection, init_db, utc_now
from scholarflow_api.schemas import AgentExecuteRequest, AgentPlanRequest, ProjectCreate
from scholarflow_api.services.agent_run_service import agent_workflow_steps


TOPICS = (
    ("检索图像超分辨率幻觉评估", "Image super resolution hallucination evaluation"),
    ("检索长文档检索问答拒答率", "Long document retrieval question answering refusal rate"),
)
DISTRACTOR = "Evidence RAG faithfulness and grounded evidence evaluation"


class AgentTaskRetrievalTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "SCHOLARFLOW_DB_PATH": str(Path(folder) / "project.sqlite3"),
            "SCHOLARFLOW_MODEL_PROVIDER": "local",
            "SCHOLARFLOW_RAG_EMBEDDING_PROVIDER": "local",
            "SCHOLARFLOW_ABSTRACT_TRANSLATION": "0",
            "SCHOLARFLOW_ALLOW_ABSTRACT_TRANSFER": "0",
            "OPENALEX_EMAIL": "", "CROSSREF_MAILTO": "", "OPENALEX_API_KEY": "",
        }))
        self.enterContext(patch.object(literature, "RETRIEVAL_CACHE_TTL_SECONDS", 0))
        self.enterContext(patch.object(literature, "request_text", side_effect=self.remote))
        self.calls = []
        self.failures = set()
        self.titles = [DISTRACTOR, *(title for _, title in TOPICS)]
        init_db()
        self.project = main.create_project(ProjectCreate(title="Study", keyword="evidence RAG")).model_dump()

    def remote(self, url):
        params = parse_qs(urlsplit(url).query)
        source = "openalex" if "search" in params else "arxiv"
        self.calls.append((source, (params.get("search") or params["search_query"])[0]))
        if source in self.failures:
            raise OSError("offline: credential=NEVER_ECHO_THIS")
        if source == "arxiv":
            return '<feed xmlns="http://www.w3.org/2005/Atom"/>'
        return json.dumps({"results": [
            {"display_name": title, "publication_year": int(utc_now()[:4]),
             "abstract_inverted_index": {word: [i] for i, word in enumerate(title.split())}}
            for title in self.titles
        ]})

    def call(self, task, tool="literature_search", project=None):
        self.calls.clear()
        with get_connection() as db:
            registry = main.build_agent_tool_registry(db)
            context = ToolContext("run", project or self.project, task, {})
            return qualify_tool_result(registry.run(tool, context))

    def test_task_search_review_and_current_question_share_only_the_memory_key(self):
        for n, (task, title) in enumerate(TOPICS, start=1):
            for tool in ("literature_search", "direction_review"):
                result = self.call(task, tool)
                self.assertEqual([p["title"] for p in result.data["papers"]], [title])
                trace = result.summary_metrics["search_trace"]
                self.assertEqual(trace["fallback_reason"], "")
                self.assertEqual(trace["missing_concepts"], [])
                self.assertTrue(trace["matched_concepts"])
                self.assertEqual(set(trace["sources"]), {"arxiv", "openalex"})
                self.assertEqual(self.calls[0], ("arxiv", literature.build_arxiv_query(trace["query"])))
                self.assertEqual(self.calls[1], ("openalex", trace["query"]))
                self.assertIn("super" if n == 1 else "document", trace["query"].lower())
                self.assertEqual(set(trace["queries"]), {q for s, q in self.calls if s == "openalex"})
                self.assertEqual(output_summary({tool: result.data})[tool]["search_trace"], trace)
                artifact = main.get_artifact(result.data["artifact_id"])
                self.assertEqual(json.loads(artifact.content_json)["search_trace"], trace)
                if tool == "direction_review":
                    self.assertEqual(json.loads(artifact.content_json)["memory_direction"], "evidence RAG")
                self.assertIn(trace["query"], artifact.content_markdown)
            self.assertEqual(result.data["round"], n)
            answer = self.call(task, "research_memory_query")
            self.assertFalse(self.calls)
            response = json.loads(answer.data["artifact"]["content_json"])
            self.assertEqual(response["question"], task)
            self.assertTrue(response["source_chunks"] or response["hits"])
            self.assertTrue(response["claims"])
            self.assertEqual(
                {ref["paper_title"] for claim in response["claims"] for ref in claim["evidence_refs"]}, {title},
            )
            self.assertEqual(response["direction_memory"]["direction"], "evidence RAG")
            self.assertEqual(response["total_memories"], n)
            with get_connection() as db:
                records = db.execute(
                    "SELECT direction,round_index FROM paper_memories WHERE project_id=? ORDER BY round_index",
                    (self.project["id"],),
                )
                self.assertEqual([tuple(row) for row in records], [("evidence RAG", i + 1) for i in range(n)])

    def test_only_allowlisted_terms_leave_and_replay_is_deterministic(self):
        task = TOPICS[0][0] + "，用表格；笔记：PRIVATE_NOTES /Users/private/Alpha.txt api_key=NONPUBLIC123"
        result = self.call(task)
        calls = list(self.calls)
        self.assertTrue(calls)
        self.assertEqual(self.call(task).summary_metrics["search_trace"], result.summary_metrics["search_trace"])
        self.assertEqual(calls, self.calls)
        for tool in ("literature_search", "direction_review"):
            trace = self.call(task, tool).summary_metrics["search_trace"]
            self.assertTrue(self.calls)
            self.assertNotRegex(json.dumps([self.calls, trace], ensure_ascii=False), r"PRIVATE|NONPUBLIC|表格|/Users|Alpha|api_key")
        other = main.create_project(ProjectCreate(title="Other", keyword="evidence RAG")).model_dump()
        self.assertEqual(self.call(task, "research_memory_query", other).data["total_memories"], 0)
        self.assertEqual(main.list_project_papers(other["id"]), [])

    def test_project_fallback_is_explicit_and_unsafe_request_does_not_fall_back(self):
        result = self.call("请检索相关论文，用表格回答")
        self.assertTrue(self.calls)
        self.assertTrue(result.summary_metrics["search_trace"]["fallback_reason"])
        self.assertEqual(self.calls[1][1].lower(), "evidence rag")
        for tool in ("literature_search", "direction_review"):
            result = self.call("请检索 /Users/private/Alpha.txt API_KEY=NONPUBLIC123", tool)
            self.assertFalse(self.calls)
            self.assertEqual(result.status, "blocked")
            trace = result.summary_metrics["search_trace"]
            self.assertEqual((trace["query"], trace["sources"], trace["status"]), ("", [], "blocked"))
            self.assertNotIn("NONPUBLIC", repr(result))
            self.assertEqual(agent_workflow_steps({tool: result.data}, [], utc_now())[0].status, "blocked")

    def test_source_failure_is_not_no_hits_or_a_leaked_exception(self):
        for tool in ("literature_search", "direction_review"):
            self.failures = {"arxiv", "openalex"}
            result = self.call(TOPICS[0][0], tool)
            self.assertNotIn("NEVER_ECHO_THIS", repr(result))
            self.assertEqual(result.status, "retryable_error")
            self.assertEqual(result.summary_metrics["search_trace"]["status"], "failed")
            self.assertEqual(agent_workflow_steps({tool: result.data}, [], utc_now())[0].status, "error")
            self.assertNotIn("artifact_id", result.data)
        self.failures = {"arxiv"}
        partial = self.call(TOPICS[0][0])
        self.assertNotIn("NEVER_ECHO_THIS", repr(partial))
        self.assertEqual(partial.status, "partial")
        self.assertEqual(partial.summary_metrics["search_trace"]["failed_sources"], ["arxiv"])
        self.assertEqual(partial.summary_metrics["search_trace"]["status"], "partial")
        self.failures.clear()
        self.titles.clear()
        empty = self.call(TOPICS[0][0])
        self.assertEqual(empty.status, "blocked")
        self.assertEqual(empty.summary_metrics["search_trace"]["status"], "empty")
        self.assertEqual(agent_workflow_steps({"literature_search": empty.data}, [], utc_now())[0].status, "blocked")

    def test_chinese_prefix_does_not_turn_a_private_parameter_or_note_into_a_topic(self):
        for task in ("查找api_key=POPE", "查找token:VQA", "请搜索文献，备注：RAG拒答",
                     "查询sk-test-PSNR", "检索备注：图像分割", "检索[REDACTED_RAG]"):
            with self.subTest(task=task):
                result = self.call(task)
                self.assertEqual(self.calls, [])
                self.assertEqual(result.summary_metrics["search_trace"]["status"], "blocked")
        self.call("检索图像超分辨率，必须使用PSNR/SSIM，不包含POPE")
        self.assertTrue(self.calls)
        for _, query in self.calls:
            self.assertIn("PSNR", query)
            self.assertIn("SSIM", query)
            self.assertNotIn("POPE", query)

    def test_durable_worker_keeps_the_real_trace_after_reload(self):
        from scholarflow_api.jobs.worker import DurableWorker

        plan = main.create_agent_plan(AgentPlanRequest(project_id=self.project["id"], task=TOPICS[1][0]))
        main.execute_agent_run(plan.run_id, AgentExecuteRequest(confirmed=True))
        self.assertTrue(DurableWorker("task-search").run_once())
        state = main.get_agent_run_status(plan.run_id)
        self.assertIsNotNone(state.artifact, state.run_status_summary)
        saved = json.loads(state.artifact.content_json)
        for tool in ("literature_search", "direction_review"):
            step = next(s for s in state.steps if s.tool == tool)
            trace = step.metrics["search_trace"]
            self.assertIn("document", trace["query"].lower())
            self.assertEqual(saved["tool_outputs"][tool]["search_trace"], trace)
            self.assertIn(trace["query"], state.artifact.content_markdown)

    def test_blocked_workflow_is_not_reported_as_an_empty_search(self):
        from scholarflow_api.jobs.worker import DurableWorker

        plan = main.create_agent_plan(AgentPlanRequest(project_id=self.project["id"], task="请检索 [PRIVATE_TOPIC]"))
        main.execute_agent_run(plan.run_id, AgentExecuteRequest(confirmed=True))
        self.assertTrue(DurableWorker("blocked-task").run_once())
        self.assertFalse(self.calls)
        state = main.get_agent_run_status(plan.run_id)
        self.assertEqual(state.summary_metrics["evidence_status"], "blocked")
        self.assertIn("未发起检索", state.artifact.content_markdown)
        self.assertNotIn("unknown papers", state.artifact.content_markdown)
        self.assertNotIn("unknown cards", state.artifact.content_markdown)

    def test_agent_memory_keeps_question_local_even_if_external_embeddings_are_configured(self):
        self.call(TOPICS[0][0])
        with patch.dict(os.environ, {"SCHOLARFLOW_RAG_EMBEDDING_PROVIDER": "openrouter", "OPENROUTER_API_KEY": ""}), patch(
            "scholarflow_api.rag_retrieval.OpenRouterEmbeddingProvider.embed_query", return_value=[],
        ) as external:
            result = self.call(TOPICS[0][0] + "，笔记：private notes", "research_memory_query")
            external.assert_not_called()
        self.assertTrue(result.data["raw_chunk_count"])
