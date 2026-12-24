from __future__ import annotations

import unittest

from pydantic import ValidationError

from scholarflow_api.real_paper_dataset import RealPaperDataset
from scholarflow_api.real_paper_splits import assign_splits, split_report, validate_splits, work_groups
from services.api.tests.test_real_paper_dataset_contract import case_payload, dataset_payload


class RealPaperSplitTest(unittest.TestCase):
    def setUp(self) -> None:
        self.a = case_payload()
        self.b = case_payload(case_id="case-b", paper_id="paper-b", split="test")
        self.b["question"] = "How were the controls selected for the experiment?"

    def dataset(self) -> RealPaperDataset:
        return RealPaperDataset.model_validate(dataset_payload([self.a, self.b]))

    def test_cross_split_aliases_fail_without_a_manifest(self) -> None:
        self.dataset()
        self.a["source_url"] = "https://arxiv.org/abs/2504.01234v1"
        for url in (
            "https://doi.org/10.48550/arXiv.2504.01234",
            "https://export.arxiv.org/pdf/2504.01234v3.pdf",
        ):
            self.b["source_url"] = url
            with self.subTest(url=url), self.assertRaisesRegex(ValidationError, "multiple splits"):
                self.dataset()
        self.b["split"] = "train"
        self.dataset()

    def test_manifest_bridges_aliases_transitively_even_for_unselected_resources(self) -> None:
        dataset = self.dataset()
        resources = [
            {"paper_id": "paper-a", "doi": "10.1234/Title"},
            {"paper_id": "bridge", "aliases": ["https://doi.org/10.1234/title"],
             "openalex_id": "https://openalex.org/W12345678"},
            {"paper_id": "paper-b", "openalex_id": "w12345678"},
        ]
        validate_splits(dataset.cases, resources[::2])
        with self.assertRaisesRegex(ValueError, "multiple splits"):
            validate_splits(dataset.cases, resources)
        groups = work_groups(dataset.cases, resources)
        self.assertEqual(set(groups), {"paper-a", "paper-b"})
        self.assertEqual(len(set(groups.values())), 1)
        self.assertEqual(work_groups(dataset.cases[::-1], resources[::-1]), groups)

    def test_metadata_groups_only_connected_works(self) -> None:
        for left, right in (
            ({"title": "Forest Study (Preprint)"}, {"title": "Forest: Study – v2"}),
            ({"title": "Forest Study (v1)"}, {"title": "Forest Study [Version 2]"}),
            ({"source_url": "https://www.example.org/a/v1?utm_source=test"},
             {"source_url": "http://example.org/a/v2.pdf#page=2"}),
            ({"source_hash": "d" * 64}, {"source_hash": "", "sha256": "D" * 64}),
            ({"doi": "10.1234/fixed.v1"}, {"source_url": "https://doi.org/10.1234/FIXED.v2"}),
            ({"paper_version": "2504.12345v2"}, {"arxiv_id": "2504.12345v1"}),
            ({"paper_version": "arXiv:2504.12345v2"}, {"version": "2504.12345v1"}),
            ({"work_id": "shared"}, {"aliases": ["SHARED"]}),
            ({"aliases": ["paper-b"]}, {}),
            ({"arxiv_id": "2504.01234v7"}, {"aliases": ["arXiv:2504.01234v1"]}),
            ({"paper_id": "paper-x-v1"}, {"paper_id": "paper-x-v2"}),
        ):
            with self.subTest(left=left, right=right):
                groups = work_groups([self.a | left, self.b | right])
                self.assertEqual(len(set(groups.values())), 1)
        self.a["source_url"] = "https://journals.example.org/get?id=1"
        self.b["source_url"] = "https://journals.example.org/get?id=2"
        self.assertEqual(len(set(work_groups([self.a, self.b]).values())), 2)

    def test_each_held_out_group_remains_disjoint_with_a_fixed_seed(self) -> None:
        rows = [{"paper_id": f"paper-{i}"} for i in range(10)]
        splits = assign_splits(rows)
        self.assertEqual(splits, assign_splits(reversed(rows)))
        self.assertNotEqual(splits, assign_splits(rows, seed="alternative"))
        self.assertEqual([list(splits.values()).count(key) for key in ("train", "dev", "test")],
                         [6, 2, 2])
        self.assertEqual(assign_splits([]), {})
        self.assertEqual(set(assign_splits(rows[:1]).values()), {"train"})
        self.assertEqual(set(assign_splits(rows[:2]).values()), {"train", "dev"})

    def test_bilingual_fingerprints_preserve_conditions_and_metrics(self) -> None:
        for left, translation, distinct in (
            ("What error rate does Model A report on Dataset A?",
             "模型甲在数据集甲上的错误率是多少？", "模型甲在数据集乙上的错误率是多少？"),
            ("What error rate does Model A report on Dataset B?",
             "模型甲在数据集乙上的错误率是多少？", "模型乙在数据集甲上的错误率是多少？"),
            ("How does Model A compare with Model B on Dataset C?",
             "模型甲在数据集丙上与模型乙相比表现如何？", "模型甲在数据集丙上与模型丁相比表现如何？"),
            ("What are the limitations of Model A?", "模型甲有哪些局限？", "模型乙有哪些局限？"),
            ("What does Model A use?", "模型甲采用了什么？", "模型乙采用了什么？"),
            ("Under what conditions does Model A fail?",
             "模型甲在什么条件下失效？", "模型乙在什么条件下失效？"),
            ("What accuracy did CLIP achieve on ImageNet?",
             "CLIP 在 ImageNet 上的准确率是多少？", "CLIP 在 ImageNet 上的延迟是多少？"),
            ("What accuracy did CLIP achieve on ImageNet?",
             "CLIP 模型在 ImageNet 数据集上的准确率是多少？", "CLIP 模型在 COCO 数据集上的准确率是多少？"),
            ("How high was the PSNR on Set5 at ×4?",
             "Set5 在 4× 下的 PSNR 是多少？", "Set5 在 2× 下的 PSNR 是多少？"),
            ("What is the latency for Method Alpha?",
             "Which latency does Method Alpha report?", "Which latency does Method Beta report?"),
        ):
            with self.subTest(left=left):
                self.a["question"] = left
                self.b["question"] = distinct
                validate_splits([self.a, self.b])
                self.b["question"] = translation
                with self.assertRaisesRegex(ValueError, "near-duplicate question"):
                    validate_splits([self.a, self.b])

    def test_assignments_are_stable_and_do_not_count_question_pairs_as_one_work(self) -> None:
        self.b["question"] = "Method X 在 Dataset A 上的结果是什么？"
        c = {"paper_id": "c", "question": "Did the authors report latency?",
             "domain": "systems", "case_types": ["refusal"]}
        d = {"paper_id": "d", "question": "Which samples were excluded?",
             "domain": "medicine", "case_types": ["body_fact"]}
        cases = [self.a, self.b, c, d, d | {"paper_id": "alias", "aliases": ["d"]}]
        splits = assign_splits(cases)
        self.assertEqual(splits, assign_splits(cases[::-1]))
        self.assertEqual(splits["paper-a"], splits["paper-b"])
        self.assertEqual(splits["d"], splits["alias"])
        self.assertEqual(set(splits.values()), {"train", "dev", "test"})
        cases = [case | {"split": splits[case["paper_id"]]} for case in cases]
        validate_splits(cases)
        report = split_report(cases)
        self.assertEqual(report["independent_work_count"], 4)
        self.assertIn("figure_caption", report["missing_case_types"])
        self.assertNotIn("body_fact", report["missing_case_types"])
        bilingual = report["split_coverage"][splits["paper-b"]]
        self.assertEqual(bilingual["by_language"], {"en": 1, "zh": 1})
        self.assertEqual(bilingual["independent_work_count"], 2)
        self.assertEqual(bilingual["missing_languages"], [])
        self.assertEqual(bilingual["by_case_type"]["answerable"], 2)
        self.assertEqual(bilingual["by_domain"], {"multimodal-evaluation": 2})
        empty = split_report([])
        self.assertEqual(empty["split_coverage"]["test"]["case_count"], 0)
        self.assertEqual(empty["missing_languages"], ["en", "zh"])

    def test_distinct_papers_cannot_leak_bilingual_questions(self) -> None:
        self.b["question"] = "Method Y 在 Dataset A 上的结果是什么？"
        self.dataset()
        self.b["question"] = "Method X 在 Dataset A 上的结果是什么？"
        with self.assertRaisesRegex(ValidationError, "near-duplicate question"):
            self.dataset()
        self.b["split"] = "train"
        self.dataset()
