"""Task intent, real scoring and transport diagnostics; replace only upstream responses."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from scholarflow_api import literature
from scholarflow_api.database import init_db
from scholarflow_api.direction_review import select_top_direction_papers

PROJECT = {"keyword": "evidence RAG", "title": "Memo only", "description": "Private POPE"}
SR = "Image super resolution hallucination evaluation"
DOC = "Long document retrieval question answering refusal rate"


def paper(title):
    return literature.PaperCandidate(
        title, str(datetime.now(timezone.utc).year), "Synthetic", title, "Method", "Test",
        "arxiv", "", "", "High",
    )


class AgentSearchIntentTest(unittest.TestCase):
    def intent(self, task, project=PROJECT):
        from scholarflow_api.agent_search_intent import build_agent_search_intent
        return build_agent_search_intent(task, project)

    def test_retrieval_is_not_evaluation_and_refusal_is_a_problem_group(self):
        intent = literature.build_query_intent(DOC)
        self.assertNotIn("evaluation", intent.groups)
        self.assertTrue(intent.object_groups and intent.problem_groups)
        for label, other in [(DOC, SR), (SR, DOC)]:
            papers = [paper(label), paper(other), paper("Answering simple questions")]
            self.assertEqual(literature.rank_and_deduplicate(papers, label), papers[:1])
            self.assertEqual(select_top_direction_papers(papers, label, [], 3), papers[:1])

    def test_distinct_topics_and_format_agnostic_queries(self):
        for task, label in [
            ("检索图像超分辨率幻觉评估", SR),
            ("检索长文档检索问答拒答率", DOC),
            ("Find hallucination evaluation for image super-resolution.", SR),
        ]:
            intent = self.intent(task)
            self.assertEqual(intent.query.lower(), label.lower())
            self.assertFalse(intent.fallback_reason or intent.blocked_reason)
            self.assertEqual(intent, self.intent(task + "，请只返回可定位证据，按表格输出，不要总结。"))
            self.assertEqual(intent, self.intent(task + "，必须可定位原文证据，返回表格"))
            self.assertEqual(intent, self.intent(task, {"keyword": "VQA"}))

    def test_generic_tasks_fall_back_but_private_scopes_never_become_topics(self):
        for generic in ("请根据我的研究方向检索相关论文，对比已有方法的局限，提出一个可以验证的研究问题。",
                        "Find evidence and stop safely when it is insufficient.", "Run this workflow"):
            result = self.intent(generic)
            self.assertEqual(result.query, "evidence RAG")
            self.assertTrue(result.fallback_reason)
        for unsafe in ("检索 /Users/local/POPE-secret.pdf", "private note: RAG refusal rate",
                       "api_key=sk-test-PSNR", "检索 <PRIVATE_TOPIC>", "参考 https://example.invalid/POPE"):
            result = self.intent(unsafe)
            self.assertFalse(result.query or result.concepts or result.fallback_reason, unsafe)
            self.assertTrue(result.blocked_reason, unsafe)
        self.assertFalse(self.intent("检索相关论文", {"keyword": "<TOKEN>", "description": "RAG"}).query)
        mixed = self.intent("检索图像超分辨率 PSNR，笔记：私有 POPE，token=abc1234")
        self.assertEqual(mixed.query.lower(), "image super resolution psnr")
        self.assertNotIn("abc1234", repr(mixed))
        self.assertFalse(self.intent("检索无法识别的私有主题", {}).query)

    def test_aliases_coverage_and_explicit_constraints(self):
        from scholarflow_api.agent_search_intent import filter_agent_candidates, search_concept_coverage
        intent = self.intent("检索超分辨率 SISR super-resolution，必须使用 PSNR，排除 LPIPS")
        accepted = paper("SISR PSNR")
        rejected = [paper("SISR PSNR LPIPS"), paper("SISR only"), paper("Other PSNR")]
        self.assertNotIn("lpips", intent.query.lower())
        self.assertEqual(filter_agent_candidates(intent, [accepted, *rejected]), [accepted])
        matched, missing = search_concept_coverage(intent, [paper("图像超分 SISR")])
        self.assertEqual(len(matched), 1)
        self.assertEqual([item.lower() for item in missing], ["psnr"])
        self.assertEqual(search_concept_coverage(intent, [accepted.to_dict()]), (intent.concepts, []))
        self.assertFalse(self.intent("检索 PSNR，必须使用 SSIM，排除 SSIM").query)

    def test_task_constraints_apply_before_rank_limit_and_do_not_affect_manual(self):
        self.temp_database()
        intent = self.intent("检索图像超分辨率幻觉评估，排除 POPE")
        noisy, relevant = paper(SR + " POPE " + SR), paper(SR)
        with patch.object(literature, "search_arxiv", return_value=[noisy, relevant]) as source:
            result = literature.search_literature(intent.query, 1, ["arxiv"], agent_intent=intent)
            self.assertEqual(result.papers, [relevant])
            self.assertGreaterEqual(result.relevance_coverage["filtered_count"], 1)
            self.assertTrue(source.called)
            for call in source.call_args_list:
                query = call.args[0].lower()
                self.assertNotRegex(query, r"pope|vqa|object hallucination|visual grounding")
                self.assertRegex(query, r"super[- ]resolution|sisr")
            manual = literature.search_literature(intent.query, 2, ["arxiv"])
            self.assertIn(noisy.title, [p.title for p in manual.papers])

    def test_unknown_or_contradictory_request_must_not_use_project_default(self):
        for task in ("检索三维流体湍流", "检索 XYZ 评估", "Find astrophysics papers", "VQA，必须使用私有数据",
                     "检索物体幻觉，排除幻觉", "检索 PSNR，必须使用 xyzSecret"):
            intent = self.intent(task)
            self.assertFalse(intent.query, task)
            self.assertTrue(intent.blocked_reason)

    def test_year_constraints_are_local_only_and_a_missing_year_does_not_pass(self):
        from scholarflow_api.agent_search_intent import filter_agent_candidates
        papers = [paper("RAG benchmark") for _ in range(4)]
        for item, year in zip(papers, ["2022", "2023", "2024", ""]):
            item.year = year
        for task in ("检索 RAG，限定 2023-2024 年", "RAG papers since 2023", "检索 2023 年以来的 RAG 论文"):
            intent = self.intent(task)
            self.assertEqual(intent.query, "RAG", task)
            self.assertEqual(filter_agent_candidates(intent, papers), papers[1:3], task)
        self.assertFalse(self.intent("检索 2025-2021 年的 RAG").query)
        self.assertEqual(self.intent("RAG 2020 年前的论文").max_year, 2019)
        self.assertEqual(self.intent("检索近三年 RAG 论文").min_year, datetime.now(timezone.utc).year - 2)

    def test_metric_lists_do_not_authorize_paths_or_truncated_queries(self):
        from scholarflow_api.agent_search_intent import allows_query
        intent = self.intent("检索超分辨率，必须使用 PSNR/SSIM，不用 LPIPS")
        self.assertEqual(intent.required_concepts, ["PSNR", "SSIM"])
        self.assertEqual(intent.excluded_concepts, ["LPIPS"])
        self.assertFalse(self.intent("检索 /home/RAG/VQA/papers").query)
        self.assertFalse(self.intent("检索超分辨率，必须使用 VLM VQA POPE CHAIR COCO").query)
        self.assertFalse(allows_query(intent, intent.query + " benchmark method survey dataset"))

    def test_another_field_keeps_primary_object_and_constraints(self):
        self.temp_database()
        intent = self.intent("请检索医学图像分割评估，必须使用 SSIM，排除 COCO")
        self.assertNotIn("rag", intent.query.lower())
        positive = paper("Medical image segmentation SSIM evaluation")
        cases = [paper("Medical SSIM evaluation"), paper(positive.title + " COCO"),
                 paper("Medical image segmentation evaluation"), positive]
        with patch.object(literature, "search_arxiv", return_value=cases):
            result = literature.search_literature(intent.query, 1, ["arxiv"], agent_intent=intent)
            self.assertEqual([p.title for p in result.papers], [positive.title])

    def test_anonymous_expansion_cannot_smuggle_additional_text(self):
        from scholarflow_api.agent_search_intent import allows_query
        intent = self.intent("检索超分辨率")
        for suffix in (" privateXYZ", " /Users/local/my.pdf", " table", " [SECRET]", " VQA"):
            self.assertFalse(allows_query(intent, intent.query + suffix))

    def temp_database(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"SCHOLARFLOW_DB_PATH": str(Path(root) / "query.sqlite3")}))
        init_db()

    def test_trace_distinguishes_attempts_cache_and_skipped_requests(self):
        self.temp_database()
        with patch.object(literature, "search_arxiv", return_value=[]) as source, patch.object(
            literature, "search_openalex",
            side_effect=literature.SourceDegradedError("openalex", "query", 503, "Unavailable"),
        ):
            first = literature.search_literature("图像修复")
            self.assertEqual(first.attempted_queries, [call.args[0] for call in source.call_args_list])
            self.assertTrue(set(first.attempted_queries) - set(first.expanded_queries))
            self.assertEqual({row["status"] for row in first.source_attempts}, {"failed", "fetched", "skipped"})
            source.reset_mock()
            second = literature.search_literature("图像修复", sources=["arxiv"])
            source.assert_not_called()
            self.assertEqual({row["status"] for row in second.source_attempts}, {"cached"})
            self.assertEqual(second.attempted_queries, first.attempted_queries)
            third = literature.search_literature("图像修复", sources=["openalex"])
            self.assertEqual(third.attempted_queries, ["图像修复"])

    def test_agent_failures_do_not_disclose_source_payload(self):
        self.temp_database()
        intent = self.intent("检索超分辨率")
        with patch.object(literature, "search_arxiv", side_effect=RuntimeError("https://private.invalid")), \
                patch.object(literature, "search_openalex",
                             side_effect=literature.SourceDegradedError("openalex", "private", 503, "private")):
            result = literature.search_literature(intent.query, agent_intent=intent)
            self.assertNotIn("private", repr(result))
            self.assertTrue(any("503" in line for line in result.errors))
            self.assertEqual({row["status"] for row in result.source_attempts}, {"failed", "skipped"})
