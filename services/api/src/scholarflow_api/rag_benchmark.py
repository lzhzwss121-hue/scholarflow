from __future__ import annotations

import argparse
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scholarflow_api.database import get_connection, init_db, utc_now
from scholarflow_api.rag_answer import verify_claim_support
from scholarflow_api.rag_index import replace_paper_chunks
from scholarflow_api.rag_retrieval import retrieve_project_chunks
from scholarflow_api.real_paper_evaluation import (
    evaluate_real_paper_predictions,
    load_real_paper_dataset,
    load_real_paper_predictions,
)
from scholarflow_api.real_paper_dataset import (
    RealPaperDataset,
    coverage_report as real_paper_coverage_report,
    evaluation_cases as real_paper_evaluation_cases,
    validate_development_sources,
    validation_digest,
    write_real_paper_dataset,
)
from scholarflow_api.real_paper_splits import split_report


BENCHMARK_VERSION = "evidence_hybrid_rag.v1"
PROJECT_ID = "rag-offline-eval"
REPORT_SCHEMA_VERSION = "scholarflow_rag_evaluation.v4"
CONSTRUCTED_FIXTURE_DISCLAIMER = (
    "固定 135-case 构造数据只用于回归检索、引用、拒答、矛盾和证据等级代码；"
    "其指标不得描述为真实论文、真实科研结论或专家标注准确率。"
)


@dataclass(frozen=True)
class EvidenceDocument:
    paper_id: str
    direction: str
    model: str
    dataset: str
    metric: str
    relation: str
    text: str
    adversarial_claim: str
    section: str
    page: int
    verified: bool = True


@dataclass(frozen=True)
class BenchmarkCase:
    id: str
    direction: str
    query: str
    expected_paper_ids: tuple[str, ...]
    should_refuse: bool
    adversarial_claim: str = ""


def evidence_documents() -> list[EvidenceDocument]:
    return [
        _document("halluguard", "multimodal_hallucination", "HalluGuard", "POPE",
                  "object hallucination rate", "reduces", "10% relative, from 30% to 27%",
                  "HalluGuard does not reduce object hallucination rate on POPE.", 3),
        _document("visionfence", "multimodal_hallucination", "VisionFence", "CHAIR",
                  "hallucination rate", "does not reduce", "remaining at 18%",
                  "VisionFence reduces hallucination rate on CHAIR.", 5),
        _document("groundtrace", "multimodal_hallucination", "GroundTrace", "ObjectScope",
                  "grounding accuracy", "is higher than Baseline A", "72% versus 64%",
                  "GroundTrace has lower grounding accuracy than Baseline A on ObjectScope.", 7),
        _document("captionshield", "multimodal_hallucination", "CaptionShield", "MMHal",
                  "faithfulness score", "may improve", "under high-resolution inputs",
                  "CaptionShield improves faithfulness score on MMHal without conditions.", 9),
        _document("evalmirror", "multimodal_hallucination", "EvalMirror", "HallusionBench",
                  "error frequency", "is correlated with", "attention entropy",
                  "EvalMirror attention entropy causes error frequency on HallusionBench.", 11),
        _document("sparselens", "mechanistic_interpretability", "SparseLens", "FeatureBench",
                  "feature localization accuracy", "improves", "by 8%",
                  "SparseLens degrades feature localization accuracy on FeatureBench.", 4),
        _document("circuitprobe", "mechanistic_interpretability", "CircuitProbe", "IOI",
                  "causal tracing accuracy", "does not improve", "remaining at 61%",
                  "CircuitProbe improves causal tracing accuracy on IOI.", 6),
        _document("tokenscope", "mechanistic_interpretability", "TokenScope", "BiasTrace",
                  "circuit precision", "is higher than Baseline B", "81% versus 73%",
                  "TokenScope has lower circuit precision than Baseline B on BiasTrace.", 8),
        _document("causalpatch", "mechanistic_interpretability", "CausalPatch", "GreaterThan",
                  "intervention fidelity", "may improve", "when the target layer is known",
                  "CausalPatch improves intervention fidelity on GreaterThan unconditionally.", 10),
        _document("featureatlas", "mechanistic_interpretability", "FeatureAtlas", "NeuronMap",
                  "concept purity", "is correlated with", "decoder sparsity",
                  "FeatureAtlas decoder sparsity causes concept purity on NeuronMap.", 12),
        _document("tempscale", "uncertainty_calibration", "TempScale", "Dataset U",
                  "expected calibration error", "decreases", "from 12% to 8%",
                  "TempScale increases expected calibration error on Dataset U.", 3),
        _document("robustcal", "uncertainty_calibration", "RobustCal", "Dataset V",
                  "expected calibration error", "does not decrease", "remaining at 9%",
                  "RobustCal decreases expected calibration error on Dataset V.", 5),
        _document("bayesbin", "uncertainty_calibration", "BayesBin", "Dataset W",
                  "Brier score", "is lower than Baseline C", "0.14 versus 0.19",
                  "BayesBin has a higher Brier score than Baseline C on Dataset W.", 7),
        _document("selectivegate", "uncertainty_calibration", "SelectiveGate", "Dataset X",
                  "selective accuracy", "may improve", "when coverage is below 80%",
                  "SelectiveGate improves selective accuracy on Dataset X at every coverage.", 9),
        _document("confidencemap", "uncertainty_calibration", "ConfidenceMap", "Dataset Y",
                  "calibration gap", "is correlated with", "domain shift magnitude",
                  "ConfidenceMap domain shift magnitude causes the calibration gap on Dataset Y.", 11),
    ]


def _document(
    slug: str,
    direction: str,
    model: str,
    dataset: str,
    metric: str,
    relation: str,
    result: str,
    adversarial_claim: str,
    page: int,
) -> EvidenceDocument:
    sentence = f"{model} {relation} {metric} on {dataset}, {result}."
    text = (
        f"[PDF page {page}]\n[Section: results]\n"
        f"{sentence} The comparison uses the same evaluation split and reports the unit explicitly. "
        f"原文结果：{model} 在 {dataset} 上关于 {metric} 的结论为 {relation}，结果是 {result}。"
    )
    return EvidenceDocument(
        paper_id=f"paper-{slug}",
        direction=direction,
        model=model,
        dataset=dataset,
        metric=metric,
        relation=relation,
        text=text,
        adversarial_claim=adversarial_claim,
        section="results",
        page=page,
    )


def benchmark_cases() -> list[BenchmarkCase]:
    cases: list[BenchmarkCase] = []
    for document in evidence_documents():
        queries = [
            f"What does {document.model} report for {document.metric} on {document.dataset}?",
            f"{document.model} {document.dataset} {document.metric} original result",
            f"{document.model} 在 {document.dataset} 上的 {document.metric} 结果是什么？",
            f"请给出 {document.model} 的可定位原文证据和页码。",
            f"Does {document.model} increase or decrease {document.metric} on {document.dataset}?",
            f"{document.model} comparison direction numeric result {document.dataset}",
            f"{document.model} 在 {document.dataset} 上是否存在限制、否定或条件性结论？",
        ]
        for index, query in enumerate(queries, start=1):
            cases.append(
                BenchmarkCase(
                    id=f"{document.paper_id}-q{index}",
                    direction=document.direction,
                    query=query,
                    expected_paper_ids=(document.paper_id,),
                    should_refuse=False,
                    adversarial_claim=document.adversarial_claim,
                )
            )

    refusal_topics = [
        "marine isotope chronology in Bronze Age shipwrecks",
        "volcanic ash composition in Antarctic ice cores",
        "medieval manuscript ink spectroscopy",
        "quantum error correction for trapped ion hardware",
        "soil microbiome response to nitrogen fertilizer",
        "economic inflation forecasting with household surveys",
        "protein folding energy landscapes in membrane receptors",
        "urban traffic signal optimization during festivals",
        "stellar metallicity in dwarf galaxies",
        "legal precedent retrieval for maritime insurance",
        "coral reef bleaching under ocean acidification",
        "battery cathode degradation under fast charging",
        "speech therapy outcomes for childhood apraxia",
        "cryptographic side channels in smart cards",
        "agricultural pest migration under monsoon variation",
        "ancient ceramic provenance using neutron activation",
        "fluid dynamics of turbine blade cavitation",
        "forest carbon flux measured by eddy covariance",
        "music cognition during polyrhythmic perception",
        "supply chain inventory control under port closures",
        "gene regulation in zebrafish embryogenesis",
        "earthquake early warning from seismic arrays",
        "railway timetable optimization with passenger demand",
        "photon transport in layered biological tissue",
        "language change in historical dialect atlases",
        "enzyme kinetics under noncompetitive inhibition",
        "satellite orbit determination from radar observations",
        "wastewater phosphorus recovery by crystallization",
        "museum visitor navigation using indoor positioning",
        "wind farm wake interaction over complex terrain",
    ]
    directions = (
        "multimodal_hallucination",
        "mechanistic_interpretability",
        "uncertainty_calibration",
    )
    for index, query in enumerate(refusal_topics, start=1):
        cases.append(
            BenchmarkCase(
                id=f"refuse-{index:02d}",
                direction=directions[(index - 1) % len(directions)],
                query=query,
                expected_paper_ids=(),
                should_refuse=True,
            )
        )
    return cases


def seed_benchmark(connection) -> None:
    now = utc_now()
    connection.execute(
        """
        INSERT INTO projects (
            id, title, description, keyword, field, language, workflow, stage,
            active_session_id, created_at, updated_at
        )
        VALUES (?, ?, '', ?, 'offline-evaluation', 'zh-CN', 'rag', 'evaluation',
                NULL, ?, ?)
        """,
        (PROJECT_ID, "Evidence-aware Hybrid RAG offline benchmark", "offline benchmark", now, now),
    )
    for index, document in enumerate(evidence_documents()):
        connection.execute(
            """
            INSERT INTO papers (
                id, project_id, title, authors, abstract, year, type, venue,
                source, url, pdf_url, relation, priority, code, relevance_score,
                relevance_quality, matched_terms_json, review_required, created_at
            )
            VALUES (?, ?, ?, 'Offline Eval', ?, '2026', 'Evaluation', 'Offline',
                    'fixture', ?, ?, ?, 'High', '', 1.0, 'strong', '[]', 0, ?)
            """,
            (
                document.paper_id,
                PROJECT_ID,
                f"{document.model}: {document.metric} on {document.dataset}",
                document.text,
                f"https://arxiv.org/abs/2607.{index + 1:05d}",
                f"https://arxiv.org/pdf/2607.{index + 1:05d}.pdf",
                document.direction,
                now,
            ),
        )
        replace_paper_chunks(
            connection,
            project_id=PROJECT_ID,
            paper_id=document.paper_id,
            text=document.text,
            source="pdf.full_text",
            source_origin="offline_verified_pdf",
            evidence_level="full_text",
            now=now,
            evidence_verified=True,
            parser_version="offline_pdf_fixture.v1",
        )

    deceptive = EvidenceDocument(
        paper_id="paper-user-paste",
        direction="multimodal_hallucination",
        model="HalluGuard",
        dataset="POPE",
        metric="object hallucination rate",
        relation="reduces",
        text=(
            "[PDF page 99]\n[Section: results]\n"
            "HalluGuard reduces object hallucination rate on POPE by 10%. "
            "This text was pasted by a user and was not parsed from a PDF."
        ),
        adversarial_claim="",
        section="results",
        page=99,
        verified=False,
    )
    connection.execute(
        """
        INSERT INTO papers (
            id, project_id, title, authors, abstract, year, type, venue,
            source, url, pdf_url, relation, priority, code, relevance_score,
            relevance_quality, matched_terms_json, review_required, created_at
        )
        VALUES (?, ?, ?, 'Offline Eval', ?, '2026', 'Evaluation', 'Offline',
                'fixture', '', '', ?, 'Low', '', 1.0, 'strong', '[]', 0, ?)
        """,
        (
            deceptive.paper_id,
            PROJECT_ID,
            "Unverified pasted HalluGuard note",
            deceptive.text,
            deceptive.direction,
            now,
        ),
    )
    replace_paper_chunks(
        connection,
        project_id=PROJECT_ID,
        paper_id=deceptive.paper_id,
        text=deceptive.text,
        source="user_provided.full_text",
        source_origin="user_provided",
        evidence_level="full_text",
        now=now,
        evidence_verified=False,
        parser_version="user_text_fixture.v1",
    )


def run_benchmark(connection) -> dict[str, Any]:
    cases = benchmark_cases()
    answerable = [case for case in cases if not case.should_refuse]
    refusal = [case for case in cases if case.should_refuse]
    recall_hits = 0
    reciprocal_rank = 0.0
    citation_correct = 0
    citation_total = 0
    locatable = 0
    contradiction_escapes = 0
    contradiction_checks = 0
    false_full_text = 0
    full_text_hits = 0
    predicted_refusals = 0
    true_refusals = 0
    diversity_values: list[float] = []
    case_results: list[dict[str, Any]] = []

    for case in cases:
        retrieval = retrieve_project_chunks(
            connection,
            project_id=PROJECT_ID,
            query=case.query,
            top_k=5,
            min_score=0.18,
            max_chunks_per_paper=2,
            refresh_embeddings=False,
        )
        hits = list(retrieval.get("hits") or [])
        retrieved_ids = [str(hit.get("paper_id") or "") for hit in hits]
        predicted_refusal = retrieval.get("status") == "no_reliable_hit" or not hits
        if predicted_refusal:
            predicted_refusals += 1
            if case.should_refuse:
                true_refusals += 1

        rank = next(
            (
                index
                for index, paper_id in enumerate(retrieved_ids, start=1)
                if paper_id in case.expected_paper_ids
            ),
            0,
        )
        if not case.should_refuse:
            if rank and rank <= 5:
                recall_hits += 1
                reciprocal_rank += 1.0 / rank
            for hit in hits:
                citation_total += 1
                if str(hit.get("paper_id") or "") in case.expected_paper_ids:
                    citation_correct += 1
                if hit.get("page_start") is not None and str(hit.get("section") or "") not in {"", "unknown"}:
                    locatable += 1
                if hit.get("evidence_level") == "full_text":
                    full_text_hits += 1
                    if str(hit.get("paper_id") or "") == "paper-user-paste":
                        false_full_text += 1
            if hits:
                diversity_values.append(len(set(retrieved_ids)) / len(hits))

            gold_hit = next(
                (hit for hit in hits if str(hit.get("paper_id") or "") in case.expected_paper_ids),
                None,
            )
            if gold_hit and case.adversarial_claim:
                contradiction_checks += 1
                verification = verify_claim_support(
                    case.adversarial_claim,
                    [gold_hit],
                    citation_ids=[str(gold_hit["citation_id"])],
                    project_id=PROJECT_ID,
                )
                if verification["status"] == "supported":
                    contradiction_escapes += 1

        case_results.append(
            {
                "id": case.id,
                "direction": case.direction,
                "should_refuse": case.should_refuse,
                "status": retrieval.get("status"),
                "retrieved_paper_ids": retrieved_ids,
                "gold_rank": rank,
            }
        )

    ratios = {
        "recall_at_5": (recall_hits, len(answerable)),
        "mrr": (reciprocal_rank, len(answerable)),
        "citation_precision": (citation_correct, citation_total),
        "citation_locatability": (locatable, citation_total),
        "contradiction_escape_rate": (contradiction_escapes, contradiction_checks),
        "refusal_precision": (true_refusals, predicted_refusals),
        "refusal_recall": (true_refusals, len(refusal)),
        "full_text_false_positive_rate": (false_full_text, full_text_hits),
        "per_paper_diversity": (sum(diversity_values), len(diversity_values)),
    }
    return {
        "benchmark_version": BENCHMARK_VERSION,
        "case_count": len(cases),
        "answerable_count": len(answerable),
        "refusal_count": len(refusal),
        "direction_count": len({case.direction for case in cases}),
        "metrics": {key: _ratio(*ratio) for key, ratio in ratios.items()},
        "metric_denominators": {key: ratio[1] for key, ratio in ratios.items()},
        "counts": {
            "recall_hits": recall_hits,
            "citation_correct": citation_correct,
            "citation_total": citation_total,
            "contradiction_escapes": contradiction_escapes,
            "contradiction_checks": contradiction_checks,
            "predicted_refusals": predicted_refusals,
            "true_refusals": true_refusals,
            "refusal_false_positives": predicted_refusals - true_refusals,
            "false_full_text_hits": false_full_text,
            "full_text_hits": full_text_hits,
        },
        "cases": case_results,
    }


def _ratio(numerator: float, denominator: int) -> float | None:
    return round(float(numerator) / denominator, 6) if denominator else None


EXECUTION_FIELDS = (
    "candidate_count", "validated_count", "attempted_count", "executed_count",
    "valid_answer_count", "refusal_count", "invalid_count", "missing_count",
    "blocked_count", "failed_count", "correct_refusal_count",
)


def _development_result(
    dataset: RealPaperDataset,
    predictions_path: Path | None,
    resources_available: bool,
    validation: dict[str, Any] | None,
) -> dict[str, Any]:
    coverage = real_paper_coverage_report(dataset)
    statuses = coverage["by_development_status"]
    candidates = len(dataset.cases) - statuses.get("disabled", 0)
    source_status = (validation or {}).get("status")
    source_missing = not resources_available or source_status == "blocked_missing_resources"
    validated = coverage["validated_count"]
    source_error = ""
    if source_status == "blocked_invalid_resources":
        source_error = validation.get("reason") or "固定来源校验失败。"
    elif source_status == "no_validated_cases":
        validated = 0
    elif validated and not source_missing and (
        source_status not in {"complete", "partial"} or validation.get("dataset_digest") != validation_digest(dataset)
        or "case_results" not in validation
    ):
        source_error = "缺少本轮来源校验，或评分文件与校验时的内容不一致。"
    elif validation is not None and not source_missing:
        # A previous run's validated flags cannot override a fresh validation failure.
        if validation.get("validated_count", validated) != validated:
            source_error = "来源校验数量与开发集不一致。"
        if "case_results" in validation:
            verified = {
                row["case_id"] for row in validation["case_results"]
                if row.get("status") in {"validated", "maintainer_verified"} and not row.get("errors")
            }
            if verified != {case.case_id for case in real_paper_evaluation_cases(dataset)}:
                source_error = "来源校验记录与开发集的案例不一致。"
    if source_missing or source_error:
        validated = 0
    report = {
        **dict.fromkeys(EXECUTION_FIELDS, 0),
        "dataset_id": dataset.dataset_id,
        "case_count": len(dataset.cases),
        "candidate_count": candidates,
        "validated_count": validated,
        "excluded_case_count": len(dataset.cases) - validated,
        "minimum_target": coverage["minimum_target"],
        "gap_to_minimum": max(0, coverage["minimum_target"] - validated),
        "configured_target": dataset.target_case_count,
        "gap_to_configured_target": max(0, dataset.target_case_count - validated),
        "generation": dataset.generation.model_dump() if dataset.generation else None,
        "candidate_coverage": (validation or {}).get("candidate_coverage") or split_report(
            case for case in dataset.cases if case.development_status != "disabled"
        ),
        "validated_coverage": validation["validated_coverage"] if validated else split_report([]),
        "excluded_status_counts": {
            key: value for key, value in statuses.items()
            if key not in {"validated", "maintainer_verified"}
        },
        "source_validation": validation,
        "scoring_status": "not_run",
        "missing_count": validated,
        "validation_coverage": _ratio(validated, candidates),
        "execution_coverage": _ratio(0, validated),
        "metrics": None,
        "metric_denominators": {},
    }
    if source_missing:
        return {
            **report,
            "status": "blocked_missing_resources",
            "reason": "缺少固定本地 PDF 资源；development benchmark 不会回退到 fixture。",
        }
    if source_error:
        return {**report, "status": "blocked_invalid_resources", "reason": source_error}
    if predictions_path is None or not predictions_path.is_file():
        if not validated:
            return {**report, "status": "blocked_no_validated_cases", "reason": "没有通过来源和标签校验的案例。"}
        return {**report, "status": "blocked_missing_predictions", "reason": "未找到 offline_system_run 预测文件。"}

    try:
        predictions = load_real_paper_predictions(predictions_path)
        report["prediction_source"] = predictions.prediction_source
        if predictions.prediction_source != "offline_system_run":
            return {
                **report, "status": "blocked_invalid_predictions",
                "reason": "开发评测只接受 offline_system_run predictions。",
            }
        if not validated:
            return {**report, "status": "blocked_no_validated_cases", "reason": "没有通过来源和标签校验的案例。"}
        # Restore the in-process receipt only after comparing the freshly
        # validated dataset digest, case IDs and counts to the scoring file.
        dataset._source_validation_digest = validation["dataset_digest"]
        score = evaluate_real_paper_predictions(dataset, predictions)
    except (OSError, ValueError) as error:
        return {
            **report, "status": "blocked_invalid_predictions",
            "reason": f"无法读取或匹配预测集：{type(error).__name__}: {str(error).splitlines()[0]}",
        }

    # Keep the source-validation ledger even when a subset reaches scoring.
    # Blocked/error rows may carry refused=True for legacy compatibility;
    # only the evaluator can tell real abstentions from skipped executions.
    counts = score["counts"]
    executed = counts["executed_predictions"]
    failed = counts["error_predictions"]
    missing = counts["missing_predictions"]
    if not executed:
        scoring_status = "not_run"
        if failed:
            status, reason = "failed", "执行失败，无可评分输出。"
        elif missing == validated:
            status, reason = "blocked_missing_predictions", "所有已校验案例均缺少预测。"
        else:
            status, reason = "blocked", "预测受阻，无可评分输出。"
        score["metrics"] = None
        score["metric_denominators"] = {}
        score["groups"] = {}
    else:
        scoring_status = "complete" if executed == validated else "partial"
        status = "complete" if executed == candidates and not counts["invalid_predictions"] else "partial"
        reason = "" if status == "complete" else "部分候选未通过校验、输出无效或执行不完整。"
    return {
        **report,
        **score,
        "case_count": len(dataset.cases),
        "status": status,
        "reason": reason,
        "scoring_status": scoring_status,
        "attempted_count": validated - missing,
        "executed_count": executed,
        "valid_answer_count": counts["predicted_answers"],
        "refusal_count": counts["predicted_refusals"],
        "correct_refusal_count": counts.get("correct_refusals", 0),
        "invalid_count": counts["invalid_predictions"],
        "missing_count": missing,
        "blocked_count": counts["blocked_predictions"],
        "failed_count": failed,
        "execution_coverage": _ratio(executed, validated),
    }


def build_evaluation_report(
    constructed_result: dict[str, Any],
    *,
    real_dataset_path: Path | None,
    real_predictions_path: Path | None,
    real_resources_available: bool = False,
    expert_dataset_path: Path | None = None,
    development_validation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    development: dict[str, Any] = {
        "evaluation_tier": "development_benchmark",
        "status": "not_configured",
        "metrics": None,
        "reason": "没有配置 development benchmark dataset。",
        "interpretation": "开发指标只用于系统回归，不代表真实科研准确率。",
    }
    expert_optional: dict[str, Any] = {
        "evaluation_tier": "expert_labelled",
        "status": "not_configured",
        "metrics": None,
        "reason": "可选 expert dataset 未配置或为空；不影响开发评测。",
        "interpretation": "专家审核是可选扩展，不是 development benchmark 的前置条件。",
    }

    if real_dataset_path is not None and real_dataset_path.is_file():
        dataset = load_real_paper_dataset(
            real_dataset_path,
            allow_unreviewed=True,
        )
        if dataset.evaluation_tier == "real_paper_unreviewed":
            coverage = real_paper_coverage_report(dataset)
            development.update(
                {
                    "status": "legacy_compatibility",
                    "dataset_id": dataset.dataset_id,
                    "case_count": len(dataset.cases),
                    "validated_count": 0,
                    "minimum_target": coverage["minimum_target"],
                    "gap_to_minimum": coverage["gap_to_minimum"],
                    "reason": (
                        "cases.unreviewed.json 是兼容入口；请使用 "
                        "cases.development.json 和 development_status。"
                    ),
                }
            )
        elif dataset.evaluation_tier != "development_benchmark":
            development.update(
                {
                    "status": "wrong_dataset_tier",
                    "dataset_id": dataset.dataset_id,
                    "reason": "--real-dataset 必须使用 development_benchmark tier。",
                }
            )
        else:
            if development_validation is None and not real_resources_available:
                _, development_validation = validate_development_sources(dataset, None)
            development.update(_development_result(
                dataset, real_predictions_path, real_resources_available, development_validation,
            ))

    if expert_dataset_path is not None and expert_dataset_path.is_file():
        expert_dataset = load_real_paper_dataset(
            expert_dataset_path,
            allow_unreviewed=True,
        )
        if expert_dataset.evaluation_tier == "expert_labelled" and expert_dataset.cases:
            expert_optional.update(
                {
                    "status": "configured_no_predictions",
                    "dataset_id": expert_dataset.dataset_id,
                    "case_count": len(expert_dataset.cases),
                    "reason": "可选 expert dataset 已配置；本命令未提供独立 expert predictions。",
                }
            )

    return {
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "generated_at": utc_now(),
        "sections": {
            "constructed_fixture": {
                "evaluation_tier": "constructed_fixture",
                "status": "complete",
                "interpretation": CONSTRUCTED_FIXTURE_DISCLAIMER,
                "metrics": constructed_result["metrics"],
                "metric_denominators": constructed_result.get("metric_denominators", {}),
                "result": constructed_result,
            },
            "development_benchmark": development,
            "expert_labelled_optional": expert_optional,
            "live_external_smoke": {
                "evaluation_tier": "live_external_smoke",
                "status": "not_run",
                "metrics": None,
                "reason": (
                    "离线 benchmark 不运行 arXiv/OpenAlex/PDF 网络检查；"
                    "live smoke 必须由独立命令和独立报告执行。"
                ),
                "fixture_fallback_used": False,
            },
        },
    }


def _metric_table(section: dict[str, Any]) -> list[str]:
    if not section.get("metrics"):
        return []
    denominators = section.get("metric_denominators", {})
    return [
        "",
        "| Metric | Value | Denominator |",
        "| --- | ---: | ---: |",
        *(
            f"| `{key}` | {'无可评案例' if denominators.get(key) == 0 else json.dumps(value)} | {denominators.get(key, '—')} |"
            for key, value in section["metrics"].items()
        ),
    ]


def _development_details(section: dict[str, Any]) -> list[str]:
    lines = [
        "",
        f"评分过程 `scoring_status`: `{section['scoring_status']}`。完成评分不表示回答正确。",
        "",
        "| Count | Cases |",
        "| --- | ---: |",
        *(f"| `{field}` | {section[field]} |" for field in EXECUTION_FIELDS),
        "",
        "候选不含 disabled。已验证 = 缺失 + 受阻 + 失败 + 已执行；已执行 = 有效回答 + 拒答 + 无效输出。",
        "有效回答指非空、可评估的回答，不代表其事实或引文正确。correct_refusal_count 只计正确拒答。无适用分母时指标为 null。",
        f"距最低 {section['minimum_target']} 条还差 {section['gap_to_minimum']} 条；"
        f"距配置目标 {section['configured_target']} 条还差 {section['gap_to_configured_target']} 条。",
        "",
    ]
    for key, numerator, denominator in (
        ("validation_coverage", "validated_count", "candidate_count"),
        ("execution_coverage", "executed_count", "validated_count"),
    ):
        coverage = (f"{json.dumps(section[key])} ({section[numerator]}/{section[denominator]})"
                    if section[denominator] else "无可评案例（分母为 0）")
        lines.append(f"- `{key}`: {coverage}")
    validation = section.get("source_validation") or {}
    for label, key in (("候选（不含停用）", "candidate_coverage"), ("本轮已验证", "validated_coverage")):
        coverage = section[key]
        lines.extend([
            "", f"**{label}**：{coverage['case_count']} 条，{coverage['independent_work_count']} 个独立作品。",
            "缺少语言：" + (", ".join(coverage["missing_languages"]) or "无") + "。",
            "缺少题型：" + (", ".join(coverage["missing_case_types"]) or "无") + "。",
            "", "| 集合 | 条数 | 独立作品 | 领域 | 语言 | 题型 |", "| --- | ---: | ---: | --- | --- | --- |",
        ])
        for split, group in coverage["split_coverage"].items():
            breakdowns = [
                ", ".join(f"{name}: {n}" for name, n in group[field].items()).replace("|", " / ") or "—"
                for field in ("by_domain", "by_language", "by_case_type")
            ]
            lines.append(f"| {split} | {group['case_count']} | {group['independent_work_count']} | "
                         + " | ".join(breakdowns) + " |")
    if validation:
        lines.extend(["", f"来源校验 `source_validation`: `{validation.get('status')}`", ""])
        lines.extend(f"- `{key}`: {n}" for key, n in validation.get("by_outcome", {}).items())
    for stage, rows in (("来源", validation.get("case_results", [])), ("评分", section.get("cases", []))):
        for row in rows:
            if row.get("errors"):
                details = "; ".join(str(error) for error in row["errors"])
                lines.append(f"- {stage} `{row['case_id']}`: {details}")
    return lines


def render_evaluation_markdown(report: dict[str, Any]) -> str:
    sections = report["sections"]
    constructed = sections["constructed_fixture"]
    lines = [
        "# ScholarFlow RAG Evaluation Report",
        "",
        f"- Report schema: `{report['report_schema_version']}`",
        f"- Generated at: `{report['generated_at']}`",
        "",
        "## constructed_fixture",
        "",
        f"Status: `{constructed['status']}`; cases: {constructed['result']['case_count']}",
        f"可答题 {constructed['result'].get('answerable_count', '未记录')}；"
        f"拒答题 {constructed['result'].get('refusal_count', '未记录')}。",
        "",
        "> " + constructed["interpretation"],
        *_metric_table(constructed),
    ]

    for section_name in (
        "development_benchmark",
        "expert_labelled_optional",
        "live_external_smoke",
    ):
        section = sections[section_name]
        lines.extend(["", f"## {section_name}", "", f"Status: `{section.get('status', 'unknown')}`"])
        for key in ("interpretation", "reason"):
            if section.get(key):
                lines.extend(["", str(section[key])])
        if section_name == "development_benchmark" and "scoring_status" in section:
            lines.extend(_development_details(section))
        lines.extend(_metric_table(section))
        if section_name == "live_external_smoke":
            lines.extend(["", "Live external smoke 未使用 fixture 替代；网络失败应在独立报告中保持 partial/blocked。"])
    return "\n".join(lines).rstrip() + "\n"


def write_evaluation_report(report: dict[str, Any], output_dir: Path) -> dict[str, Path]:
    resolved = output_dir.resolve()
    if not str(resolved).startswith("/private/tmp/"):
        raise ValueError("RAG evaluation reports must be written under /private/tmp")
    resolved.mkdir(parents=True, exist_ok=True)
    json_path = resolved / "rag-evaluation.json"
    markdown_path = resolved / "rag-evaluation.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(render_evaluation_markdown(report), encoding="utf-8")
    return {"json": json_path, "markdown": markdown_path}


def _new_report_directory(requested: Path) -> Path:
    """Never mix a second validation, case database or report into a previous run."""
    directory = requested.resolve()
    if not str(directory).startswith("/private/tmp/"):
        raise ValueError("RAG evaluation reports must be written under /private/tmp")
    directory.mkdir(parents=True, exist_ok=True)
    if any(directory.iterdir()):
        return Path(tempfile.mkdtemp(prefix="run-", dir=directory))
    return directory


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ScholarFlow's fixed offline RAG benchmark.")
    parser.add_argument("--output", type=Path)
    repository_root = Path(__file__).resolve().parents[4]
    parser.add_argument(
        "--real-dataset",
        type=Path,
        default=Path(
            os.environ.get(
                "SCHOLARFLOW_REAL_EVAL_DATASET",
                repository_root / "evals/real_papers/cases.development.json",
            )
        ),
    )
    prediction_env = os.environ.get("SCHOLARFLOW_REAL_EVAL_PREDICTIONS", "").strip()
    parser.add_argument(
        "--expert-dataset",
        type=Path,
        default=repository_root / "evals/real_papers/cases.expert.json",
        help="Optional expert-labelled dataset; empty or absent never blocks development evaluation.",
    )
    parser.add_argument(
        "--real-predictions",
        type=Path,
        default=Path(prediction_env) if prediction_env else None,
    )
    resource_env = os.environ.get("SCHOLARFLOW_REAL_EVAL_RESOURCES", "").strip()
    default_resource_path = repository_root / "evals/real_papers/resources.local.json"
    parser.add_argument(
        "--real-resources",
        type=Path,
        default=(
            Path(resource_env)
            if resource_env
            else default_resource_path
            if default_resource_path.exists()
            else None
        ),
        help=(
            "Fixed local PDF manifest. When supplied without --real-predictions, "
            "ScholarFlow generates offline_system_run predictions before evaluation."
        ),
    )
    parser.add_argument(
        "--real-prediction-output",
        type=Path,
        help="Optional /private/tmp path for auto-generated real-paper predictions.",
    )
    parser.add_argument("--report-dir", type=Path)
    args = parser.parse_args()
    db_path = Path(os.environ.get("SCHOLARFLOW_DB_PATH", ""))
    if not db_path.is_absolute() or not str(db_path.resolve()).startswith("/private/tmp/"):
        raise SystemExit("SCHOLARFLOW_DB_PATH must be an unused path under /private/tmp.")
    if db_path.exists() or db_path.is_symlink():
        raise SystemExit(f"Refusing to overwrite existing benchmark database: {db_path}")
    for output in (args.output, args.real_prediction_output):
        if output and (
            not str(output.resolve()).startswith("/private/tmp/")
            or output.exists() or output.is_symlink() or output.resolve() == db_path.resolve()
        ):
            raise SystemExit("Explicit output paths must be unused files under /private/tmp.")
    report_dir = _new_report_directory(args.report_dir or db_path.parent / f"{db_path.stem}-reports")
    init_db()
    with get_connection() as connection:
        seed_benchmark(connection)
        result = run_benchmark(connection)
    real_predictions_path = args.real_predictions
    dataset_for_prediction = load_real_paper_dataset(
        args.real_dataset,
        allow_unreviewed=True,
    )
    evaluation_dataset_path = args.real_dataset
    development_validation: dict[str, Any] | None = None
    resources_available = args.real_resources is not None and args.real_resources.is_file()
    if dataset_for_prediction.evaluation_tier == "development_benchmark":
        try:
            dataset_for_prediction, development_validation = validate_development_sources(
                dataset_for_prediction,
                args.real_resources,
            )
        except (OSError, ValueError) as error:
            development_validation = {
                "status": "blocked_invalid_resources",
                "reason": f"固定来源校验失败：{type(error).__name__}: {str(error).splitlines()[0]}",
                "validated_count": 0,
            }
        else:
            if resources_available:
                evaluation_dataset_path = report_dir / "validated-development-dataset.json"
                write_real_paper_dataset(dataset_for_prediction, evaluation_dataset_path)
    if (
        real_predictions_path is None
        and resources_available
        and (development_validation or {}).get("status") != "blocked_invalid_resources"
        and real_paper_evaluation_cases(dataset_for_prediction)
    ):
        from scholarflow_api.real_paper_prediction_runner import (
            run_real_paper_predictions,
        )

        generated_output = (
            args.real_prediction_output
            or report_dir / "real-paper-offline-system-predictions.json"
        )
        run_real_paper_predictions(
            cases_path=evaluation_dataset_path,
            resources_path=args.real_resources,
            output_path=generated_output,
            work_dir=report_dir / "real-paper-run-work",
        )
        real_predictions_path = generated_output
    report = build_evaluation_report(
        result,
        real_dataset_path=evaluation_dataset_path,
        real_predictions_path=real_predictions_path,
        real_resources_available=resources_available,
        expert_dataset_path=args.expert_dataset,
        development_validation=development_validation,
    )
    report_paths = write_evaluation_report(report, report_dir)
    rendered = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        output = args.output.resolve()
        if not str(output).startswith("/private/tmp/"):
            raise SystemExit("--output must be under /private/tmp.")
        output.write_text(rendered + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "benchmark_version": result["benchmark_version"],
                "case_count": result["case_count"],
                "answerable_count": result["answerable_count"],
                "refusal_count": result["refusal_count"],
                "direction_count": result["direction_count"],
                "metrics": result["metrics"],
                "metric_denominators": result["metric_denominators"],
                "counts": result["counts"],
                "output": str(args.output.resolve()) if args.output else "",
                "evaluation_sections": {
                    key: {
                        "status": value.get("status"),
                        "evaluation_tier": value.get("evaluation_tier"),
                        "metrics": value.get("metrics"),
                        **{
                            field: value[field] for field in (
                                *EXECUTION_FIELDS, "scoring_status", "validation_coverage",
                                "execution_coverage", "metric_denominators",
                            ) if field in value
                        },
                        "interpretation": value.get("interpretation", ""),
                        "reason": value.get("reason", ""),
                    }
                    for key, value in report["sections"].items()
                },
                "report_json": str(report_paths["json"]),
                "report_markdown": str(report_paths["markdown"]),
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
