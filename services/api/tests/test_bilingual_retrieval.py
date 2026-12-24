"""Exercise production indexing, FTS5 and reranking without a network provider."""
from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scholarflow_api.database import get_connection, init_db, utc_now
from scholarflow_api.rag_index import index_paper_abstract
from scholarflow_api.rag_retrieval import (
    build_fts5_query,
    retrieval_anchor_terms,
    retrieve_project_chunks,
    split_query_intent,
)


ZH = "如何检测物体幻觉？"
EN = "How to detect object hallucination?"
ABSTRACTS = {
    "zh": "本文提出一个检测物体幻觉的新方法，在自然场景中通过可见证据对齐评估物体的真实性与定位准确性。",
    "en": "Our method detects object hallucination in complex visual scenes through careful evidence alignment.",
    "unrelated": "该论文通过特殊方式检测污水中重金属浓度，并分析不同过滤方法在现场治理中的实际效果。",
}


class BilingualRetrievalTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.dict(os.environ, {
            "SCHOLARFLOW_DB_PATH": str(Path(folder.name) / "probe.sqlite3"),
            "SCHOLARFLOW_RAG_EMBEDDING_PROVIDER": "disabled",
        }))
        init_db()
        self.db = self.enterContext(get_connection())
        for name, abstract in ABSTRACTS.items():
            self.index(name, abstract)

    def index(self, name, abstract, title="Alpha"):
        now = utc_now()
        self.db.execute(
            "INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)",
            (name, "Study", now, now),
        )
        self.db.execute(
            "INSERT INTO papers(id,project_id,title,abstract,created_at) VALUES(?,?,?,?,?)",
            (name, name, title, abstract, now),
        )
        chunks = index_paper_abstract(self.db, project_id=name, paper_id=name, abstract=abstract,
                                      source_origin="fixture", now=now)
        self.assertEqual(len(chunks), 1)

    def search(self, project, question, mode="disabled", **filters):
        with patch.dict(os.environ, {"SCHOLARFLOW_RAG_EMBEDDING_PROVIDER": mode}):
            return retrieve_project_chunks(self.db, project_id=project, query=question, top_k=3, **filters)

    def test_both_languages_in_both_directions_and_query_modes(self):
        for mode in ("disabled", "local"):
            for question in (ZH, EN):
                for project in ("zh", "en"):
                    with self.subTest(mode=mode, question=question, project=project):
                        result = self.search(project, question, mode)
                        self.assertEqual((result["fts_candidate_chunks"], result["returned_hits"]), (1, 1))
                        self.assertEqual(result["retrieval_mode"], "hybrid" if mode == "local" else "lexical_only")
                        self.assertEqual(result["hits"][0]["paper_id"], project)
                        self.assertEqual(result["hits"][0]["candidate_source"], "fts5_bm25")
                        self.assertEqual(result["matched_concepts"], ["object hallucination"])
                        self.assertEqual(result["missing_concepts"], [])
                        self.assertEqual(result["fts_query"], build_fts5_query(question))
            self.assertEqual(self.search("zh", "检测", mode)["returned_hits"], 1)

    def test_weak_only_candidate_cannot_answer_topic_query(self):
        for mode in ("disabled", "local"):
            for question in (ZH, EN):
                with self.subTest(mode=mode, question=question):
                    result = self.search("unrelated", question, mode)
                    self.assertEqual(result["fts_candidate_chunks"], 1)
                    self.assertEqual(result["returned_hits"], 0)
                    self.assertEqual(result["rejected_by_relevance_gate"], 1)
                    self.assertEqual(result["matched_concepts"], [])
                    self.assertEqual(result["missing_concepts"], ["object hallucination"])
        self.index("partial_word", "本文检测物体的空间方向，另一项研究讨论光照导致的幻觉，分别指出不同实验中的现象和限制。")
        self.assertFalse(self.search("partial_word", ZH)["hits"])

    def test_title_and_generic_facet_alone_cannot_match_the_scientific_topic(self):
        self.index("facet", "Our study analyses translation between languages. Baseline: a bilingual dictionary.",
                   title="Object hallucination baseline")
        self.assertFalse(self.search("facet", "物体幻觉 baseline")["hits"])
        self.assertFalse(self.search("facet", "object hallucination")["hits"])

    def test_duplicate_aliases_do_not_inflate_coverage_or_local_similarity(self):
        for mode in ("disabled", "local"):
            original = self.search("zh", "物体幻觉和视觉定位", mode)
            repeated = self.search("zh", "物体幻觉 对象幻觉 object hallucination 物体幻觉 和 visual grounding", mode)
            self.assertEqual(repeated["query_anchor_terms"], ["object hallucination", "visual grounding"])
            self.assertEqual(repeated["matched_concepts"], ["object hallucination"])
            self.assertEqual(repeated["missing_concepts"], ["visual grounding"])
            self.assertEqual(repeated["hits"][0]["anchor_coverage"], 0.5)
            self.assertEqual(original["hits"], repeated["hits"])
            self.assertEqual(original["fts_query"], repeated["fts_query"])
            self.assertEqual(repeated["hits"], self.search("zh", repeated["query"], mode)["hits"])

    def test_legacy_index_uses_original_chinese_bigrams_without_rebuild(self):
        self.index("novel", "本文系统讨论城市空间中噪声干扰的多源分离算法，进一步对比不同采集设备下各项指标的实际表现。")
        before = self.db.execute("SELECT lexical_text FROM paper_chunks WHERE paper_id='novel'").fetchone()[0]
        self.assertIn("噪声 声干 干扰", before)
        result = self.search("novel", "如何检测噪声干扰？")
        self.assertEqual(result["fts_candidate_chunks"], 1)
        self.assertEqual(result["matched_concepts"], ["噪声干扰"])
        self.assertEqual(before, self.db.execute(
            "SELECT lexical_text FROM paper_chunks WHERE paper_id='novel'").fetchone()[0])
        self.assertIn("物体幻觉", retrieval_anchor_terms(ZH))
        self.assertIn("object hallucination", retrieval_anchor_terms(ZH))
        self.assertIn("幻觉", build_fts5_query(EN))

    def test_research_objects_and_metrics_match_in_either_language(self):
        for index, (task, title, expected) in enumerate([
            ("检索图像超分辨率幻觉评估", "Image super-resolution hallucination evaluation",
             ["image super resolution", "hallucination"]),
            ("检索长文档检索问答拒答率", "Long document retrieval question answering refusal rate",
             ["long document", "retrieval question answering", "refusal rate"]),
        ]):
            project = f"topic-{index}"
            self.index(project, title + " was studied in this work.")
            for query in (task, title):
                result = self.search(project, query)
                self.assertEqual(result["matched_concepts"], expected)
                self.assertEqual(result["missing_concepts"], [])

    def test_aliases_do_not_displace_primary_pairs_in_a_long_query(self):
        terms = " ".join(f"biology{i}" for i in range(26))
        self.assertIn('"物体 体幻 幻觉"', build_fts5_query(ZH + terms))
        self.assertIn('"物体 体幻 幻觉"', build_fts5_query(EN + terms))
        self.assertEqual(self.search("zh", "物体幻觉 hallucination")["query_anchor_terms"],
                         ["object hallucination"])
        self.assertNotIn("private", build_fts5_query("物体幻觉 [PRIVATE_NOTE]"))
        self.assertNotIn("notes", build_fts5_query("物体幻觉 private notes: my log"))
        self.assertIn("ssim", build_fts5_query("PSNR/SSIM"))
        self.assertEqual(self.search("zh", "请查找文献，如何检测物体幻觉？请用表格形式回答")["query_anchor_terms"],
                         ["object hallucination"])

    def test_polarity_and_hedging_do_not_dilute_model_and_dataset(self):
        self.index("probe", "VisionTest is correlated with reconstruction error on SampleSet when blur is low.")
        for question in (
            "VisionTest 在 SampleSet 上是否存在限制、否定或条件性结论？",
            "请说明 VisionTest 在 SampleSet 上的前提、肯定或否定性陈述。",
        ):
            result = self.search("probe", question)
            self.assertEqual(result["returned_hits"], 1)
            self.assertEqual(result["matched_concepts"], ["visiontest", "sampleset"])
            self.assertNotIn("否定", result["query_anchor_terms"])
            self.assertIn("否定", result["scientific_query"])
            self.assertFalse(self.search("unrelated", question)["hits"])

    def test_format_exclusions_and_private_placeholders_do_not_become_positive_anchors(self):
        question = "请用中文回答，如何检测物体幻觉？排除医学图像。仅返回 JSON。笔记：/Users/local/demo.pdf api_key=TEST_PLACEHOLDER"
        result = self.search("zh", question)
        self.assertEqual(result["query_anchor_terms"], ["object hallucination"])
        for key in ("json", "医学", "users", "placeholder", "笔记"):
            self.assertNotIn(key, result["fts_query"])
            self.assertNotIn(key, result["scientific_query"])
        self.index("medical", "这项研究通过实验来检测医学图像中的物体幻觉，并测量错误定位，使用独立数据集对比多种结果。")
        self.assertEqual(self.search("medical", ZH)["returned_hits"], 1)
        self.assertFalse(self.search("medical", question)["hits"])
        self.assertFalse(self.search("medical", "object hallucination, excluding medical images")["hits"])
        self.assertNotIn("medical", split_query_intent("object hallucination, excluding medical images")["scientific_query"])
        self.assertFalse(self.search("zh", "请用表格返回 [REDACTED]")["fts_query"])

    def test_bounded_quoted_terms_project_and_evidence_filters(self):
        result = self.search("zh", '物体幻觉" OR (NOT NEAR * ' + " ".join(f"other{i}" for i in range(60)))
        terms = result["fts_query"].split(" OR ")
        self.assertLessEqual(len(terms), 24)
        self.assertTrue(all(re.fullmatch(r'"[^"]{2,80}"', term) for term in terms))
        self.assertEqual(build_fts5_query("物"), "")
        self.assertEqual(self.search("zh", "物")["returned_hits"], 0)
        self.assertEqual(self.search("zh", ZH, paper_ids=["en"])["candidate_chunks"], 0)
        full = self.search("zh", ZH, evidence_levels=["full_text"])
        self.assertEqual(full["missing_concepts"], ["object hallucination"])
        self.assertEqual(full["returned_hits"], 0)


def compare_runs():
    """Compact actual outputs; can also run against the previous retriever."""
    trial = BilingualRetrievalTest()
    try:
        trial.setUp()
        for project in ABSTRACTS:
            for mode in ("disabled", "local"):
                for question in (ZH, EN, "检测"):
                    result = trial.search(project, question, mode)
                    yield {
                        "project": project, "provider": mode, "query": question,
                        "fts": build_fts5_query(question), "anchors": result["query_anchor_terms"],
                        "candidates": result["fts_candidate_chunks"], "hits": result["returned_hits"],
                        "relevance_rejected": result["rejected_by_relevance_gate"],
                        "score_rejected": result.get("rejected_by_min_score"),
                    }
    finally:
        trial.doCleanups()
