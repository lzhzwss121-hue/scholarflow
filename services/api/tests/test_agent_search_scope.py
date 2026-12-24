"""Real ranking and persistence. The only remote dependency is the search HTTP response."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from scholarflow_api import literature, main
from scholarflow_api.agent_core import ToolContext, qualify_tool_result
from scholarflow_api.database import get_connection, init_db, utc_now
from scholarflow_api.schemas import ProjectCreate


TASK = "检索 SwinIR Set5 x4 PSNR SSIM，仅限 OpenAlex，排除 LPIPS"
PRIMARY = "SwinIR Set5 x4 PSNR SSIM"
SECONDARY = "SwinIR Set5 x4 SSIM"
FIRST = "SwinIR on Set5 x4 reports PSNR 32.4 dB."
SECOND = "SwinIR on Set5 x4 reports SSIM 0.91."


class SearchScopeTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "SCHOLARFLOW_DB_PATH": str(Path(root) / "scope.sqlite3"),
            "SCHOLARFLOW_MODEL_PROVIDER": "local",
            "SCHOLARFLOW_ABSTRACT_TRANSLATION": "0",
            "SCHOLARFLOW_ALLOW_ABSTRACT_TRANSFER": "0",
            "OPENALEX_EMAIL": "", "CROSSREF_MAILTO": "", "OPENALEX_API_KEY": "",
        }))
        self.enterContext(patch.object(literature, "RETRIEVAL_CACHE_TTL_SECONDS", 0))
        self.enterContext(patch.object(literature, "request_text", side_effect=self.remote))
        init_db()
        self.project = main.create_project(ProjectCreate(title="Study", keyword="evidence RAG")).model_dump()
        self.requests = []
        self.returned = [
            FIRST, SECOND.replace("SwinIR", "EDSR"), SECOND.replace("x4", "x2"),
            SECOND.replace("Set5", "Set14"), SECOND + " LPIPS is also evaluated.",
        ]

    def remote(self, url):
        params = parse_qs(urlsplit(url).query)
        if "search" not in params:
            self.requests.append(("arxiv", params.get("search_query"), None))
            return '<feed xmlns="http://www.w3.org/2005/Atom"/>'
        self.requests.append(("openalex", params["search"][0], int(params["per-page"][0])))
        return json.dumps({"results": [
            {"display_name": abstract, "publication_year": int(utc_now()[:4]),
             "abstract_inverted_index": {word: [i] for i, word in enumerate(abstract.split())}}
            for abstract in self.returned
        ]})

    def call(self, task=TASK, arguments=None, missing=None, tool="literature_search", history=None):
        self.requests.clear()
        with get_connection() as db:
            context = ToolContext("r", self.project, task, {"bounded_agent": {"search_history": history or []}},
                                  arguments=arguments or {}, missing_targets=missing,
                                  step_id="supplement_1" if missing else "literature_search")
            return qualify_tool_result(main.build_agent_tool_registry(db).run(tool, context))

    def test_source_and_object_constraints_are_enforced_on_every_http_request(self):
        result = self.call()
        self.assertEqual(self.requests, [("openalex", PRIMARY, 10)])
        self.assertEqual([p["abstract"] for p in result.data["papers"]], [FIRST])
        self.assertEqual(result.data["search_facts"]["covered"], ["PSNR"])
        self.assertEqual(result.data["search_facts"]["missing"], ["SSIM"])
        self.assertEqual(result.data["search_facts"]["evidence_level"], "abstract")
        self.assertEqual(result.status, "partial")

    def test_explicit_parameters_reach_actual_transport_and_keep_first_artifact(self):
        first = self.call(TASK.replace("，仅限 OpenAlex", ""), {"sources": ["openalex"], "max_results": 2})
        self.assertEqual(self.requests, [("openalex", PRIMARY, 2)])
        self.returned = [SECOND, FIRST]
        supplement = self.call(arguments={"query": SECONDARY, "sources": ["openalex"], "max_results": 1},
                               missing=["SSIM"])
        self.assertEqual(self.requests, [("openalex", SECONDARY, 1)])
        self.assertEqual(supplement.data["search_trace"]["query"], SECONDARY)
        self.assertEqual(supplement.data["search_facts"]["covered"], ["SSIM"])
        self.assertNotEqual(first.data["artifact"]["title"], supplement.data["artifact"]["title"])
        self.assertIn(FIRST, main.get_artifact(first.data["artifact_id"]).content_json)

    def test_wrong_context_or_scope_drift_never_leaves_registry(self):
        for args in [
            {"query": "Set5 x4 SSIM"}, {"query": "EDSR Set5 x4 SSIM"}, {"query": "SwinIR Set14 x4 SSIM"},
            {"query": "SwinIR Set5 x2 SSIM"}, {"query": PRIMARY}, {"query": SECONDARY + " LPIPS"},
            {"query": SECONDARY + " privateXYZ"}, {"sources": ["arxiv"]}, {"max_results": 13},
            {"query": "https://example.invalid"}, {"project_id": "unrelated"}, {"status": "ready"},
        ]:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    self.call(arguments=args, missing=["SSIM"])
                self.assertEqual(self.requests, [])

    def test_limited_sources_also_apply_to_direction_review_and_exclusions(self):
        for task in (TASK, "仅从 OpenAlex 搜索 " + PRIMARY, PRIMARY + " excluding arXiv",
                     PRIMARY + " OpenAlex only", PRIMARY + "，不要使用 arXiv"):
            with self.subTest(task=task):
                self.call(task, tool="direction_review")
                self.assertTrue(self.requests)
                self.assertEqual({row[0] for row in self.requests}, {"openalex"})
        for task in ("仅限 SemanticScholar，" + PRIMARY, "仅限 arXiv，排除 arXiv，" + PRIMARY):
            self.assertEqual(self.call(task).status, "blocked")
            self.assertEqual(self.requests, [])

    def test_history_tightens_sources_and_does_not_override_a_task_limit(self):
        self.call(PRIMARY, tool="direction_review", history=[{"sources": ["openalex"]}])
        self.assertTrue(self.requests)
        self.assertEqual({row[0] for row in self.requests}, {"openalex"})
        blocked = self.call(TASK, tool="direction_review", history=[{"sources": ["arxiv"]}])
        self.assertEqual(blocked.status, "blocked")
        self.assertFalse(self.requests)

    def test_source_lists_unknown_conditions_and_mixed_exclusions(self):
        for task in (PRIMARY + "，不使用 arXiv 或 OpenAlex", PRIMARY + "，排除 arXiv 和 OpenAlex",
                     PRIMARY.replace("SwinIR", "DifferentNet"), PRIMARY.replace("x4", "14倍"),
                     PRIMARY.replace("x4", "x16"), PRIMARY + "，来源：DBLP"):
            with self.subTest(task=task):
                self.assertEqual(self.call(task).status, "blocked")
                self.assertEqual(self.requests, [])
        for task in (PRIMARY.replace("x4", "× 4") + "，排除 arXiv 与 LPIPS",
                     PRIMARY.replace("x4", "4 倍") + "，不要用 arXiv，排除 LPIPS",
                     "source: OpenAlex " + PRIMARY + "，排除 LPIPS",
                     PRIMARY + "，排除 LPIPS 和 arXiv", PRIMARY + " excluding LPIPS and arXiv",
                     PRIMARY + "，请勿使用 arXiv，排除 LPIPS", PRIMARY + " not from arXiv, excluding LPIPS"):
            response = self.call(task)
            self.assertEqual(self.requests, [("openalex", PRIMARY, 10)])
            self.assertEqual([p["abstract"] for p in response.data["papers"]], [FIRST])


class SearchFactsTest(unittest.TestCase):
    def test_attached_or_invalid_scale_cannot_disappear_from_query_or_fact(self):
        from scholarflow_api.agent_search_scope import search_arguments, search_facts
        for scope in ("Set5×4", "Set 5 × 4", "Set5x4", "Set5(×4)", "Set5 4×"):
            task = f"SwinIR {scope} PSNR SSIM"
            with self.subTest(scope=scope):
                self.assertEqual(search_arguments(task, {}, {})["query"], PRIMARY)
                abstract = f"SwinIR on {scope} reports PSNR 32.4 dB."
                self.assertEqual(search_facts(task, {}, [{"source": "openalex", "abstract": abstract}])["covered"],
                                 ["PSNR"])
        for scope in ("Set5×16", "Set5x16", "Set5 x2.5", "Set5 2.5x"):
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                search_arguments(f"SwinIR {scope} PSNR SSIM", {}, {})

    def test_model_can_select_only_a_subset_of_outstanding_measurements(self):
        from scholarflow_api.agent_search_scope import search_arguments
        task = PRIMARY + " LPIPS"
        self.assertEqual(
            search_arguments(task, {}, {"query": SECONDARY}, missing=["SSIM", "LPIPS"])["query"], SECONDARY,
        )
        for query in (PRIMARY, "SwinIR Set5 x4", "SwinIR Set5 x4 PSNR", "SwinIR Set5 x4 SSIM SSIM"):
            with self.assertRaises(ValueError):
                search_arguments(task, {}, {"query": query}, missing=["SSIM", "LPIPS"])

    def test_missing_query_can_only_refine_a_requested_dimension(self):
        from scholarflow_api.agent_search_scope import search_arguments, search_constraints
        constraints = search_constraints(TASK, {})
        self.assertEqual(constraints["targets"], ["PSNR", "SSIM"])
        self.assertEqual(constraints["excluded_concepts"], ["LPIPS"])
        self.assertEqual(constraints["sources"], ["openalex"])
        self.assertEqual(search_arguments(TASK, {}, {}, missing=["SSIM"])["query"], SECONDARY)
        self.assertEqual(search_arguments(TASK, {}, {"query": "SSIM Set5 SwinIR X4"}, missing=["SSIM"])["query"],
                         SECONDARY)
        for missing in ([], ["LPIPS"], ["SSIM", "COCO"]):
            with self.assertRaises(ValueError):
                search_arguments(TASK, {}, {}, missing=missing)
        with self.assertRaises(ValueError):
            search_arguments(TASK, {}, {"query": SECONDARY})

    def test_abstract_numbers_require_subject_metric_and_scale_in_the_same_sentence(self):
        from scholarflow_api.agent_search_scope import search_facts
        for abstract in (
            "SwinIR on Set5 x4 uses PSNR and SSIM to evaluate 15 samples.",
            "SwinIR on Set5 x4 does not report SSIM 0.91.", "SwinIR on Set5 x4. EDSR gives SSIM 0.91.",
            "SwinIR on Set5 x4 and EDSR report SSIM 0.91.", "SwinIR on Set14 x4 reports SSIM 0.91.",
            "SwinIR on Set5 x2 reports SSIM 0.91.", "SwinIR on Set5 x4 reports SSIM 0.91 on 20 GPUs and LPIPS.",
            "SwinIR on Set5 x4 reports SSIM 90 dB.", "SwinIR Set5 x4 SSIM 0.91 仅为假设。",
            "SwinIR on Set5 x4 may achieve PSNR 32.4 dB.",
            "SwinIR on Set5 x4 has PSNR 32.4 dB. But this result is false.",
            "SwinIR on Set5 x4 has PSNR 32.4 dB. This result was refuted.",
            "SwinIR 在 Set5 x4 上 PSNR 为31.9 dB，SSIM 为0.91。该结果被证伪。",
            "SwinIR on Set5 x4 has PSNR 32.4 dB from OtherNet.",
            "SwinIR on Set5 x4 reports PSNR 2024.",
        ):
            facts = search_facts(TASK, {}, [{"title": SECOND, "abstract": abstract, "source": "openalex"}])
            self.assertFalse(facts["covered"], abstract)
        pair = FIRST[:-1] + " and SSIM 0.91."
        facts = search_facts(TASK, {}, [{"title": "title only", "abstract": pair, "source": "openalex"}])
        self.assertEqual(facts["covered"], ["PSNR", "SSIM"])
        self.assertFalse(facts["missing"])
        chinese = "SwinIR 在 Set5 上实现 4 倍超分，峰值信噪比为 32.4 dB，结构相似性为 0.91。"
        self.assertEqual(search_facts(TASK, {}, [{"source": "openalex", "abstract": chinese}])["covered"],
                         ["PSNR", "SSIM"])

    def test_conflicting_results_remain_unresolved_and_are_not_extra_works(self):
        from scholarflow_api.agent_search_scope import search_facts
        rows = [
            {"id": str(i), "doi": "10.1234/example", "source": "openalex", "abstract": text}
            for i, text in enumerate((FIRST, SECOND, SECOND.replace("0.91", "0.81")))
        ]
        facts = search_facts(TASK, {}, rows)
        self.assertEqual(facts["work_count"], 1)
        self.assertEqual(facts["covered"], ["PSNR"])
        self.assertEqual(facts["missing"], ["SSIM"])
        self.assertEqual(facts["conflicts"], ["SSIM"])
        self.assertCountEqual(facts["values"]["SSIM"], ["0.91", "0.81"])

    def test_equivalent_psnr_notations_do_not_signal_a_conflict(self):
        from scholarflow_api.agent_search_scope import search_facts
        facts = search_facts(TASK, {}, [
            {"source": "openalex", "abstract": FIRST},
            {"source": "openalex", "abstract": FIRST.replace("32.4 dB", "32.40")},
        ])
        self.assertEqual(facts["covered"], ["PSNR"])
        self.assertEqual(facts["conflicts"], [])
        self.assertEqual(facts["work_count"], 0)

    def test_rates_and_separate_works_are_measured_without_reading_title_or_other_projects(self):
        from scholarflow_api.agent_search_scope import search_facts
        task = "检索 COCO accuracy precision recall"
        abstract = "COCO 准确率为88%，精确率为84%，召回率为80%。"
        rows = [
            {"title": abstract, "source": "arxiv", "project_id": "p"},
            {"abstract": abstract, "source": "arxiv", "project_id": "other"},
        ]
        self.assertFalse(search_facts(task, {"id": "p"}, rows)["covered"])
        rows.append({"abstract": abstract, "source": "arxiv", "project_id": "p"})
        facts = search_facts(task, {"id": "p"}, rows)
        self.assertCountEqual(facts["covered"], ["accuracy", "precision", "recall"])
        multiple = "检索 SwinIR EDSR Set5 x4 PSNR"
        ambiguous = "SwinIR and EDSR on Set5 x4 show PSNR 32.4 dB."
        self.assertFalse(search_facts(multiple, {}, [{"abstract": ambiguous, "source": "arxiv"}])["covered"])

    def test_another_method_dataset_and_scale_with_years_and_no_source_widening(self):
        from scholarflow_api.agent_search_scope import search_arguments, search_facts
        task = "从 arXiv 检索 2024 年 EDSR Set14 ×2 SSIM 和 LPIPS"
        args = search_arguments(task, {}, {}, missing=["LPIPS"])
        self.assertEqual(args["query"], "EDSR Set14 x2 LPIPS")
        self.assertEqual(args["sources"], ["arxiv"])
        paper = {"title": "EDSR", "source": "arxiv", "year": "2024",
                 "abstract": "EDSR on Set14 at 2x reports LPIPS 0.18."}
        self.assertEqual(search_facts(task, {}, [paper])["covered"], ["LPIPS"])
        for row in (dict(paper, source="openalex"), dict(paper, year="2023")):
            self.assertFalse(search_facts(task, {}, [row])["covered"])
