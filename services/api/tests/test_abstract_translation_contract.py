"""Offline direction-reading and translation contract. No real credentials or traffic."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scholarflow_api.agent_core import OpenAICompatibleProvider
from scholarflow_api.baseline_map import build_baseline_map
from scholarflow_api.direction_review import (
    build_direction_readings,
    build_direction_review_bundle,
    build_direction_scope,
    render_direction_review_json,
    render_direction_review_markdown,
    translate_abstract_to_chinese,
)


FIRST = "Only under low light, our model does not improve PSNR by 0.4 dB on Set5."
SECOND = "Accuracy increases by 12%."
ABSTRACT = FIRST + "\n" + SECOND
PAPER = {"id": "paper_unshared", "abstract": ABSTRACT, "title": "Private title", "notes": "Secret notes"}
ZH = "仅在低照度下，我们的模型未能在 Set5 上将 PSNR 提升 0.4 dB。"
ZH2 = "准确率提高了 12%。"
REMOTE = {
    "SCHOLARFLOW_ABSTRACT_TRANSLATION": "1",
    "SCHOLARFLOW_ALLOW_ABSTRACT_TRANSFER": "1",
    "SCHOLARFLOW_MODEL_PROVIDER": "deepseek",
    "DEEPSEEK_API_KEY": "synthetic-placeholder",
}


def response(translation=ZH):
    return {"translations": [
        {"source_id": "abstract:1", "quote": FIRST, "translation": translation},
        {"source_id": "abstract:2", "quote": SECOND, "translation": ZH2},
    ]}


def completion(payload):
    return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}


class AbstractTranslationContractTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, REMOTE, clear=True))
        self.transport = self.enterContext(patch.object(
            OpenAICompatibleProvider, "_post_chat_completion", return_value=completion(response()),
        ))

    def presentation(self, paper=PAPER, **kwargs):
        from scholarflow_api.abstract_translation import build_abstract_presentation
        return build_abstract_presentation(paper, **kwargs)

    def test_local_compatibility_function_never_fabricates_a_chinese_summary(self):
        os.environ["SCHOLARFLOW_MODEL_PROVIDER"] = "local"
        self.assertEqual(translate_abstract_to_chinese(PAPER), ABSTRACT)
        self.assertEqual(translate_abstract_to_chinese({"abstract": "中文原文。"}), "中文原文。")
        self.assertEqual(translate_abstract_to_chinese({"abstract": ""}), "")
        self.transport.assert_not_called()

    def test_original_language_and_missing_abstract_are_not_translations(self):
        for abstract, expected in [
            ("我们报告了 PSNR 和 SSIM。", "original_zh"),
            ("The experiments include the Chinese character 木.", "original_en"),
            ("Συγκρίνουμε δύο μεθόδους.", "original_other"),
            ("これは画像の研究です。", "original_other"),
            ("", "unavailable"),
        ]:
            with self.subTest(abstract=abstract):
                view = self.presentation({"abstract": abstract}, allow_remote=False)
                self.assertEqual(view["status"], expected)
                self.assertEqual(view["text"], abstract)
                self.assertEqual(view["original"], abstract)
                self.assertFalse(view["external_data_sent"])
        self.transport.assert_not_called()

    def test_remote_call_needs_both_explicit_permissions_supported_provider_and_key(self):
        for missing in list(REMOTE):
            with self.subTest(missing=missing), patch.dict(os.environ, {missing: ""}):
                view = self.presentation()
                self.assertEqual(view["status"], "original_en")
                self.assertEqual(view["text"], ABSTRACT)
                self.assertIn("未翻译", view["note"])
                self.assertFalse(view["external_data_sent"])
        for abstract in ("", "这是中文原文。", "We present a study. " * 400):
            self.assertFalse(self.presentation({"abstract": abstract})["external_data_sent"])
        self.assertFalse(self.presentation(allow_remote=False)["external_data_sent"])
        with patch.dict(os.environ, {"DEEPSEEK_BASE_URL": "https://unexpected.invalid"}):
            self.assertFalse(self.presentation()["external_data_sent"])
        self.transport.assert_not_called()

    def test_direction_reading_reuses_one_call_and_sends_only_source_sentences(self):
        baseline = build_baseline_map("restoration", [], [])
        for provider in ("deepseek", "openrouter"):
            with self.subTest(provider=provider), patch.dict(os.environ, {
                "SCHOLARFLOW_MODEL_PROVIDER": provider, "OPENROUTER_API_KEY": "synthetic-placeholder",
            }):
                self.transport.reset_mock()
                readings = build_direction_readings([PAPER], "restoration", baseline)
                self.transport.assert_called_once()
                wire = self.transport.call_args.args[0]
                self.assertEqual(wire["response_format"]["type"], "json_object")
                self.assertEqual(json.loads(wire["messages"][1]["content"]), {"sentences": [
                    {"source_id": "abstract:1", "quote": FIRST},
                    {"source_id": "abstract:2", "quote": SECOND},
                ]})
                bundle = build_direction_review_bundle(
                    "restoration", 1, build_direction_scope("restoration", 1), baseline, readings, 0, [],
                )
                record = json.loads(render_direction_review_json(bundle))["papers"][0]
                view = record["abstract_presentation"]
                self.assertEqual(view, readings[0].card.abstract_presentation)
                self.assertEqual(view["status"], "translated_zh")
                self.assertEqual(view["provider"], provider)
                self.assertTrue(view["model"])
                self.assertTrue(view["external_data_sent"])
                self.assertEqual(view["original"], ABSTRACT)
                self.assertEqual(view["source_id"], "paper_unshared:abstract")
                self.assertEqual(view["source"], "metadata.abstract")
                self.assertIn(ZH, view["text"])
                self.assertIn(ZH2, view["text"])
                self.assertEqual(record["abstract_translation"], view["text"])
                self.assertEqual(record["evidence_level"], "abstract_only")
                markdown = render_direction_review_markdown(bundle)
                for value in (ZH, ZH2, FIRST, SECOND, view["source_id"], provider):
                    self.assertIn(value, markdown)

    def test_memory_keeps_only_a_validated_translation_and_cites_original(self):
        from scholarflow_api.research_memory import build_memory_payload_from_reading, memory_evidence_refs

        reading, = build_direction_readings([PAPER], "restoration", build_baseline_map("restoration", [], []))
        for sent in (True, False):
            reading.card.abstract_presentation["external_data_sent"] = sent
            memory = build_memory_payload_from_reading("project", "restoration", 1, reading, "now")
            self.assertEqual(memory["abstract_translation"], ZH + " " + ZH2 if sent else "")
            refs = memory_evidence_refs(memory)
            self.assertTrue(any(ref["text"] in ABSTRACT for ref in refs))
            self.assertFalse(any(ZH in ref["text"] for ref in refs))
        self.transport.assert_called_once()

    def test_default_direction_reading_marks_english_original_in_json_and_markdown(self):
        os.environ["SCHOLARFLOW_MODEL_PROVIDER"] = "local"
        baseline = build_baseline_map("restoration", [], [])
        readings = build_direction_readings([PAPER], "restoration", baseline)
        bundle = build_direction_review_bundle(
            "restoration", 1, build_direction_scope("restoration", 1), baseline, readings, 0, [],
        )
        record = json.loads(render_direction_review_json(bundle))["papers"][0]
        self.assertEqual(record["abstract_translation"], "")
        self.assertEqual(record["abstract_presentation"]["status"], "original_en")
        markdown = render_direction_review_markdown(bundle)
        self.assertIn("英文原文", markdown)
        self.assertIn("未翻译", markdown)
        self.assertNotIn("摘要中文翻译", markdown)
        self.assertIn(SECOND, markdown)
        self.transport.assert_not_called()

    def test_provider_failure_does_not_leak_exception_or_lose_abstract(self):
        self.transport.side_effect = TimeoutError("do-not-expose-provider-error")
        view = self.presentation()
        self.assertEqual(view["status"], "original_en")
        self.assertEqual(view["text"], ABSTRACT)
        self.assertTrue(view["external_data_sent"])
        self.assertNotIn("do-not-expose", str(view))
        self.assertIn("未翻译", view["note"])

    def test_persisted_card_keeps_original_and_never_sends_supplemental_text(self):
        from scholarflow_api.database import init_db
        from scholarflow_api.schemas import PaperCardCreateRequest, ProjectCreate
        from scholarflow_api.services.workflow_runtime import (
            create_project, create_project_paper_card, list_project_paper_cards,
        )

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "SCHOLARFLOW_DB_PATH": str(Path(directory) / "test.sqlite3"),
        }):
            init_db()
            project = create_project(ProjectCreate(title="Private local project"))
            result = create_project_paper_card(project.id, PaperCardCreateRequest(
                title="Private title", abstract=ABSTRACT,
                paper_text="Unshared private full text. " * 10,
            ))
            self.transport.assert_called_once()
            wire = str(self.transport.call_args)
            self.assertNotIn("Private", wire)
            self.assertNotIn("Unshared", wire)
            self.assertEqual(result.card.evidence_level, "supplemental_text")
            presentation = result.card.abstract_presentation
            self.assertEqual(presentation.status, "translated_zh")
            self.assertEqual(presentation.original, ABSTRACT)
            self.assertIn(ZH, result.artifact.content_markdown)
            self.assertIn(FIRST, result.artifact.content_markdown)
            self.assertNotIn(ZH, result.card.signals.model_dump_json())
            restored = list_project_paper_cards(project.id)[0]
            self.assertEqual(restored.abstract_presentation, presentation)
            self.transport.assert_called_once()

    def test_legacy_or_corrupted_presentation_is_never_restored_as_a_translation(self):
        from scholarflow_api.api_helpers import enrich_paper_card_row
        from scholarflow_api.services.workflow_runtime import paper_card_from_row

        valid = self.presentation()
        self.transport.reset_mock()

        def restore(presentation, *, paper=PAPER, stored=ABSTRACT):
            row = enrich_paper_card_row({
                "id": "card", "project_id": "project", "paper_id": PAPER["id"], "paper_abstract": stored,
                "artifact_content_json": json.dumps({
                    "paper": paper,
                    "abstract_presentation": presentation,
                    "abstract_translation": "Legacy unverified translation.",
                }),
            })
            restored = paper_card_from_row(row)
            self.assertEqual(restored.evidence_level, "abstract_only")
            self.assertFalse(restored.evidence_qualification.verified)
            return restored.abstract_presentation

        self.assertEqual(restore(valid).status, "translated_zh")
        for invalid in [
            None, {}, {"status": "translated_zh"}, {**valid, "source": "pdf.full_text"},
            {**valid, "source_id": "other:abstract"}, {**valid, "original": "Other source."},
            {**valid, "external_data_sent": False}, {**valid, "external_data_sent": "false"},
            {**valid, "provider": "local"}, {**valid, "provider": []},
            {**valid, "model": ""}, {**valid, "text": ABSTRACT},
            {**valid, "text": valid["text"].replace("0.4", "0.6")},
        ]:
            with self.subTest(presentation=invalid):
                result = restore(invalid)
                if result is not None:
                    self.assertEqual(result.status, "original_en")
                    self.assertEqual(result.text, ABSTRACT)
        for case in [
            {"paper": {**PAPER, "id": "other"}},
            {"paper": {**PAPER, "abstract": "A different source."}},
            {"stored": "Updated paper abstract."},
        ]:
            with self.subTest(source=case):
                result = restore(valid, **case)
                self.assertTrue(result is None or result.status != "translated_zh")
        self.transport.assert_not_called()

    def test_named_condition_is_preserved_without_treating_a_model_as_authority(self):
        source = "Only when evaluated on Dataset A, accuracy increases by 12%."
        correct = "仅当在 Dataset A 上评估时，准确率提高了 12%。"
        for text, expected in [
            (correct, "translated_zh"),
            (correct.replace("Dataset A", "Dataset B"), "original_en"),
            ("准确率提高了 12%。", "original_en"),
            (correct.replace("12%", "12"), "original_en"),
        ]:
            with self.subTest(text=text):
                self.transport.return_value = completion({"translations": [{
                    "source_id": "abstract:1", "quote": source, "translation": text,
                }]})
                presentation = self.presentation({"abstract": source})
                self.assertEqual(presentation["status"], expected)
                self.assertEqual(presentation["text"], correct if expected == "translated_zh" else source)

    def test_swapped_measurements_and_added_sentences_do_not_become_translations(self):
        source = "We report 32 dB on Set5 and 28 dB on Set14."
        correct = "我们在 Set5 上报告 32 dB，在 Set14 上报告 28 dB。"
        for text, expected in [
            (correct, "translated_zh"),
            ("我们在 Set14 上报告 32 dB，在 Set5 上报告 28 dB。", "original_en"),
            (correct + "这一结果得到了公认。", "original_en"),
        ]:
            with self.subTest(text=text):
                self.transport.return_value = completion({"translations": [{
                    "source_id": "abstract:1", "quote": source, "translation": text,
                }]})
                self.assertEqual(self.presentation({"abstract": source})["status"], expected)

    def test_wrong_source_or_unfaithful_translation_reverts_entire_abstract(self):
        bad_source = response()
        bad_source["translations"][0]["quote"] = SECOND
        bad_id = response()
        bad_id["translations"][1]["source_id"] = "abstract:1"
        for invalid in [
            {}, {**response(), "evidence_level": "full_text"},
            bad_source, bad_id, {"translations": response()["translations"][:1]},
            response(FIRST), response("翻译：" + FIRST),
            response(ZH.replace("0.4", "0.5")), response(ZH.replace("dB", "ms")),
            response(ZH.replace("Set5", "Set14")), response(ZH.replace("未能", "能够")),
            response(ZH.replace("仅在低照度下，", "")), response(ZH.replace("低照度", "高照度")),
            response(ZH.replace("提升", "降低")),
        ]:
            with self.subTest(invalid=invalid):
                self.transport.return_value = completion(invalid)
                view = self.presentation()
                self.assertEqual(view["status"], "original_en")
                self.assertEqual(view["text"], ABSTRACT)
                self.assertTrue(view["external_data_sent"])
                self.assertIn("未翻译", view["note"])
