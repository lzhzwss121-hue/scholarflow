from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from scholarflow_api.rag_answer import render_answer_text, semantic_conflict_reasons
from scholarflow_api.real_paper_facts import measurements
from scholarflow_api.real_paper_dataset import (
    EvidenceLevel,
    EvidenceLocator,
    MachineLocator,
    RealPaperDataset,
    RealPaperEvaluationCase,
    StrictModel,
    AnswerComparisonResult,
    _contains_term,
    _parse_unordered_values,
    compare_answer_expectation,
    evidence_excerpt_checksum,
    evaluation_cases,
    load_real_paper_dataset as load_audited_real_paper_dataset,
    real_paper_dataset_json_schema,
    validate_dataset_for_evaluation,
    validation_digest,
)


PREDICTION_SCHEMA_VERSION = "real_paper_predictions.v1"
EVALUATION_REPORT_VERSION = "real_paper_report.v1"

_EVIDENCE_RANK = {
    "metadata_only": 0,
    "abstract_only": 1,
    "supplemental_text": 2,
    "full_text": 3,
}
_TRUSTED_SUPPORT_METHODS = {"exact_quote", "human"}


class PredictedCitation(StrictModel):
    citation_id: str = Field(min_length=1, max_length=500)
    project_id: str = Field(min_length=1, max_length=200)
    paper_id: str = Field(min_length=1, max_length=200)
    page: int | None = Field(default=None, ge=1)
    section: str = Field(default="", max_length=300)
    machine_locator: MachineLocator | None = None
    semantic_locator: EvidenceLocator | None = None
    # Deprecated compatibility field for older prediction fixtures.  It is not
    # treated as a machine anchor and citation_id is not compared with gold.
    locator: EvidenceLocator | None = None
    evidence_level: EvidenceLevel
    evidence_verified: bool


class PredictedClaim(StrictModel):
    statement: str = Field(min_length=1, max_length=5000)
    status: Literal["supported", "contradicted", "insufficient", "not_checked"]
    method: Literal[
        "exact_quote",
        "numeric_lexical",
        "rule_based",
        "model_checked",
        "human",
    ]
    citation_ids: list[str]
    evidence_level: EvidenceLevel


class PredictionSourceIdentity(StrictModel):
    paper_id: str = Field(min_length=1, max_length=200)
    doi: str = Field(default="", max_length=300)
    arxiv_id: str = Field(default="", max_length=200)
    openalex_id: str = Field(default="", max_length=300)
    version: str = Field(min_length=1, max_length=200)
    source_url: str = Field(min_length=1, max_length=2000)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_count: int = Field(ge=1)
    resource_identifier: str = Field(min_length=1, max_length=500)


class PredictionRuntimeMetadata(StrictModel):
    runner_version: str = Field(min_length=1, max_length=200)
    rag_service: str = Field(min_length=1, max_length=300)
    database_isolation_id: str = Field(min_length=1, max_length=200)
    ingestion_status: str = Field(min_length=1, max_length=100)
    retrieval_status: str = Field(default="", max_length=100)
    answer_status: str = Field(default="", max_length=100)
    embedding_provider: str = Field(default="", max_length=200)
    embedding_model: str = Field(default="", max_length=300)
    generation_provider: str = Field(default="", max_length=200)
    generation_model: str = Field(default="", max_length=300)
    parser_version: str = Field(default="", max_length=200)
    external_data_transfer: bool = False


class RealPaperCasePrediction(StrictModel):
    case_id: str = Field(min_length=1, max_length=200)
    project_id: str = Field(min_length=1, max_length=200)
    refused: bool
    answer_kind: Literal["answer", "no_answer"] | None = None
    answer: str = Field(default="", max_length=50000)
    execution_status: Literal["complete", "partial", "blocked", "error"] = "complete"
    error: str = Field(default="", max_length=5000)
    retrieved_citations: list[PredictedCitation]
    used_citations: list[PredictedCitation]
    claims: list[PredictedClaim]
    source_identity: PredictionSourceIdentity | None = None
    runtime_metadata: PredictionRuntimeMetadata | None = None

    @model_validator(mode="after")
    def validate_refusal_shape(self) -> "RealPaperCasePrediction":
        if self.refused and self.claims:
            raise ValueError("refused predictions must not contain generated claims")
        if self.execution_status in {"blocked", "error"} and not self.error.strip():
            raise ValueError("blocked/error predictions require an explicit error")
        return self


class RealPaperPredictionSet(StrictModel):
    schema_version: Literal["real_paper_predictions.v1"]
    prediction_set_id: str = Field(min_length=1, max_length=300)
    system_version: str = Field(min_length=1, max_length=300)
    prediction_source: Literal[
        "offline_system_run",
        "offline_test_fixture",
        "human_baseline",
    ]
    cases: list[RealPaperCasePrediction]

    @model_validator(mode="after")
    def validate_unique_cases(self) -> "RealPaperPredictionSet":
        case_ids = [case.case_id for case in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("prediction case_id values must be unique")
        if self.prediction_source == "offline_system_run":
            invalid = [
                case.case_id
                for case in self.cases
                if case.execution_status in {"complete", "partial"}
                and (case.source_identity is None or case.runtime_metadata is None)
            ]
            if invalid:
                raise ValueError(
                    "successful offline_system_run predictions require source identity and "
                    "runtime metadata: " + ", ".join(invalid)
                )
        return self


def load_real_paper_dataset(
    path: Path,
    *,
    allow_unreviewed: bool = False,
) -> RealPaperDataset:
    return load_audited_real_paper_dataset(
        path,
        allow_unreviewed=allow_unreviewed,
    )


def load_real_paper_predictions(path: Path) -> RealPaperPredictionSet:
    return RealPaperPredictionSet.model_validate_json(path.read_text(encoding="utf-8"))


def real_paper_json_schema() -> dict[str, Any]:
    return real_paper_dataset_json_schema()


def real_paper_prediction_json_schema() -> dict[str, Any]:
    return RealPaperPredictionSet.model_json_schema()


def evaluate_real_paper_predictions(
    dataset: RealPaperDataset,
    predictions: RealPaperPredictionSet,
    *,
    recall_k: int = 5,
    allow_unreviewed: bool = False,
) -> dict[str, Any]:
    if dataset.evaluation_tier not in {"development_benchmark", "expert_labelled"} and not allow_unreviewed:
        raise ValueError(
            "default evaluator accepts development_benchmark or expert_labelled datasets; "
            "legacy unreviewed evaluation requires an explicit contract-only opt-in"
        )
    if dataset.evaluation_tier == "expert_labelled":
        readiness_errors = validate_dataset_for_evaluation(dataset)
        if readiness_errors:
            raise ValueError(
                "expert dataset is not ready for formal evaluation: "
                + "; ".join(readiness_errors)
            )
    if recall_k < 1:
        raise ValueError("recall_k must be at least 1")
    selected_cases = (
        evaluation_cases(dataset)
        if dataset.evaluation_tier in {"development_benchmark", "expert_labelled"}
        else list(dataset.cases)
    )
    if dataset.evaluation_tier == "development_benchmark" and not selected_cases:
        raise ValueError("development benchmark has no validated cases")
    prediction_map = {item.case_id: item for item in predictions.cases}
    known_case_ids = {case.case_id for case in dataset.cases}
    unknown_prediction_ids = sorted(set(prediction_map) - known_case_ids)
    if unknown_prediction_ids:
        raise ValueError(
            "predictions contain unknown case_id values: "
            + ", ".join(unknown_prediction_ids)
        )

    trusted_system_run = predictions.prediction_source == "offline_system_run"
    if (trusted_system_run and dataset.evaluation_tier == "development_benchmark"
            and dataset._source_validation_digest != validation_digest(dataset)):
        raise ValueError("development scoring requires current source validation of the unchanged dataset")
    aggregate = _evaluate_cases(
        selected_cases,
        prediction_map,
        recall_k=recall_k,
        trusted_system_run=trusted_system_run,
    )
    groups = {
        "by_split": _grouped_metrics(
            selected_cases, prediction_map, key=lambda case: case.split,
            recall_k=recall_k, trusted_system_run=trusted_system_run,
        ),
        "by_domain": _grouped_metrics(
            selected_cases,
            prediction_map,
            key=lambda case: case.domain,
            recall_k=recall_k,
            trusted_system_run=trusted_system_run,
        ),
        "by_paper": _grouped_metrics(
            selected_cases,
            prediction_map,
            key=lambda case: case.paper_id,
            recall_k=recall_k,
            trusted_system_run=trusted_system_run,
        ),
        "by_evidence_level": _grouped_metrics(
            selected_cases,
            prediction_map,
            key=lambda case: case.evidence_level,
            recall_k=recall_k,
            trusted_system_run=trusted_system_run,
        ),
    }
    is_expert = dataset.evaluation_tier == "expert_labelled"
    interpretation = (
        "这些指标来自已经人工裁决的 expert_labelled 数据，但仍只衡量给定问题与定位证据上的系统表现，"
        "不自动证明论文结论或科研事实真实。"
        if is_expert
        else (
            "这些指标来自经过固定来源、版本、页码、证据片段和机器锚点确定性校验的开发案例；"
            "用于衡量系统回归表现，不代表真实科研准确率。"
            if dataset.evaluation_tier == "development_benchmark"
            else
            "这些指标来自 legacy unreviewed 数据，只用于兼容性测试；不代表真实科研准确率。"
        )
    )
    return {
        "report_schema_version": EVALUATION_REPORT_VERSION,
        "dataset_id": dataset.dataset_id,
        "prediction_set_id": predictions.prediction_set_id,
        "prediction_source": predictions.prediction_source,
        "system_version": predictions.system_version,
        "evaluation_tier": dataset.evaluation_tier,
        "review_status": (
            "adjudicated"
            if is_expert
            else "development_validated"
            if dataset.evaluation_tier == "development_benchmark"
            else "unreviewed"
        ),
        "human_review_required": dataset.evaluation_tier == "real_paper_unreviewed",
        "expert_review_available": is_expert,
        "interpretation": interpretation,
        "recall_k": recall_k,
        "case_count": len(selected_cases),
        "excluded_case_count": len(dataset.cases) - len(selected_cases),
        "metrics": aggregate["metrics"],
        "metric_denominators": aggregate["metric_denominators"],
        "counts": aggregate["counts"],
        "groups": groups,
        "cases": aggregate["cases"],
    }


def _uses_quote_spans(prediction: RealPaperCasePrediction) -> bool:
    metadata = prediction.runtime_metadata
    # Runners before v3 stored a checksum of the full retrieval block even
    # for a used citation and made neither answer field mandatory.
    return bool(metadata and re.fullmatch(
        r"real_paper_prediction_runner\.v(?:[3-9]|[1-9]\d+)", metadata.runner_version,
    ))


def _prediction_source_errors(
    case: RealPaperEvaluationCase, prediction: RealPaperCasePrediction,
) -> list[str]:
    errors = []
    if prediction.project_id != case.project_id:
        errors.append("cross_project_prediction: prediction belongs to another project")
    identity = prediction.source_identity
    if identity and (
        identity.paper_id != case.paper_id
        or identity.version != case.paper_version
        or identity.sha256 != case.source_hash
        or identity.page_count != case.source_page_count
        or identity.source_url.strip() != case.source_url.strip()
    ):
        errors.append("wrong_source_identity: prediction does not match the fixed resource")
    runtime = prediction.runtime_metadata
    if runtime and runtime.ingestion_status != "verified_full_text" and (
        _uses_quote_spans(prediction) or runtime.ingestion_status != "complete"
    ):
        errors.append("unverified_ingestion: fixed resource ingestion was not verified")
    return errors


def _published_body(
    prediction: RealPaperCasePrediction, published: list[PredictedClaim],
) -> tuple[str, bool]:
    """Recognize the production envelope only by reproducing every line and ID.

    A v1 claim-only record may omit answer. An explicitly empty modern body
    cannot fall back to the claims, nor can a body with an altered citation.
    """
    body = prediction.answer.strip()
    if (
        not _uses_quote_spans(prediction)
        and "answer" not in prediction.model_fields_set and prediction.answer_kind is None
    ):
        return "\n".join(c.statement for c in published), True
    records = [c.model_dump() for c in published]
    statements = "\n".join(c.statement for c in published)
    if body == statements:
        return body, True
    if body and any(body == render_answer_text(records, language=lang) for lang in ("en", "zh")):
        return statements, True
    # Plain v1 answers are scored separately. Allow inline IDs only when the
    # complete rendered statement (including every binding) is reproduced.
    lines = [
        (claim.statement + " " + " ".join(f"[{key}]" for key in claim.citation_ids)).strip()
        for claim in published
    ]
    if body and body == "\n".join(lines):
        return statements, True
    return body, False


def _claim_comparisons(
    case: RealPaperEvaluationCase, published: list[PredictedClaim],
) -> tuple[list[AnswerComparisonResult], bool]:
    """Every claim must pass on its own. Only independent fact keys may split."""
    expectation = case.answer_expectation
    expected = expectation.expected_value
    keys = set()
    if expectation.comparator == "unordered_set":
        keys = {_normalize_text(value) for value in expected}
    elif expectation.comparator == "required_fact_slots":
        keys = {key for key, value in expected.items() if type(value) in (int, float)}
        if len(keys) < 2:
            keys.clear()

    covered = set()
    comparisons = []
    for claim in published:
        target = expectation
        if keys:
            if expectation.comparator == "unordered_set":
                present = keys & _parse_unordered_values(claim.statement)
                subset = sorted(present)
            else:
                present = {key for key in keys if _contains_term(claim.statement, key)}
                subset = {k: v for k, v in expected.items() if k not in keys or k in present}
            if present:
                target = expectation.model_copy(update={"expected_value": subset})
                covered.update(present)
        comparisons.append(compare_answer_expectation(
            target, claim.statement, expected_reference=case.gold_claim,
        ))
    return comparisons, covered == keys


def _conflicts(
    case: RealPaperEvaluationCase, statement: str, evaluation: AnswerComparisonResult,
) -> list[str]:
    if not case.gold_claim:
        return []
    conflicts = semantic_conflict_reasons(statement, case.gold_claim)
    if evaluation.correct_without_citation:
        # The typed comparator already checked units, signs, aliases and tolerance.
        ignored = []
        if evaluation.comparator in {"numeric", "numeric_with_unit", "required_fact_slots"}:
            ignored.append("数字或单位不一致")
        if case.answer_expectation.accepted_aliases:
            ignored.extend(["数据集、指标、模型或比较对象不一致", "数字或单位不一致"])
        conflicts = [reason for reason in conflicts if not reason.startswith(tuple(ignored))]
    if any(_normalize_text(statement) == _normalize_text(trap) for trap in case.contradiction_claims):
        conflicts.append("known_contradiction: claim matches an annotated contradiction trap")
    return conflicts


def _matches_retrieval(citation: PredictedCitation, hit: PredictedCitation) -> bool:
    # The used excerpt may be shorter than the retrieved block. Never drop
    # the block identity or use the opaque ID alone to match the two.
    machine = citation.machine_locator
    if not machine or not machine.chunk_hash:
        return citation == hit
    exclude = {"machine_locator": {"evidence_excerpt_hash"}}
    return citation.model_dump(exclude=exclude) == hit.model_dump(exclude=exclude)


def _evaluate_cases(
    cases: list[RealPaperEvaluationCase],
    prediction_map: dict[str, RealPaperCasePrediction],
    *,
    recall_k: int,
    trusted_system_run: bool,
) -> dict[str, Any]:
    counts: Counter[str] = Counter(dict.fromkeys((
        "executed_predictions", "missing_predictions", "blocked_predictions",
        "error_predictions", "predicted_answers", "predicted_refusals", "invalid_predictions",
        "answerable_cases", "refusal_cases", "answer_dimension_attempts",
    ), 0))
    case_results: list[dict[str, Any]] = []

    for case in cases:
        prediction = prediction_map.get(case.case_id)
        counts["cases"] += 1
        counts["answerable_cases" if case.answerable else "refusal_cases"] += 1
        status = prediction.execution_status if prediction else "missing"
        runtime = prediction.runtime_metadata if prediction else None
        if status in {"complete", "partial"} and runtime:
            stages = {runtime.retrieval_status, runtime.answer_status, runtime.ingestion_status}
            if stages & {"error", "failed"}:
                status = "error"
            elif "blocked" in stages:
                status = "blocked"
        result = {
            "case_id": case.case_id,
            "paper_id": case.paper_id,
            "domain": case.domain,
            "evidence_level": case.evidence_level,
            "answerable": case.answerable,
            "execution_status": status,
            "answer_comparator": case.answer_expectation.comparator,
        }
        case_results.append(result)
        if prediction is None or status in {"blocked", "error"}:
            counts[f"{status}_predictions"] += 1
            error = (
                f"prediction_{status}: {prediction.error or 'runtime stage did not complete'}" if prediction
                else "missing_prediction: no system output was supplied for this case"
            )
            result.update(
                errors=[error], predicted_refusal=None, gold_rank=None,
                answer_format_valid=None, answer_value_correct=None, answer_unit_correct=None,
                required_conditions_correct=None, citation_binding_correct=None,
                final_answer_correct=None, answer_correct=None,
            )
            continue

        counts["executed_predictions"] += 1
        errors = _prediction_source_errors(case, prediction)
        source_ok = not errors
        require_quote = trusted_system_run and _uses_quote_spans(prediction)

        retrieved = prediction.retrieved_citations[:recall_k]
        rank = next(
            (
                index
                for index, citation in enumerate(retrieved, start=1)
                if source_ok and _citation_is_acceptable(citation, case)
            ),
            0,
        )
        if case.answerable and rank:
            counts["recall_hits"] += 1
            counts["reciprocal_rank_micros"] += round(1_000_000 / rank)

        used_by_id = {item.citation_id: item for item in prediction.used_citations}
        retrieved_by_id = {item.citation_id: item for item in prediction.retrieved_citations}
        retrieved_ids = Counter(item.citation_id for item in prediction.retrieved_citations)
        used_ids = Counter(item.citation_id for item in prediction.used_citations)
        valid_ids = set()
        verified_full_text_ids = set()
        citation_errors: list[str] = []
        for citation in prediction.used_citations:
            counts["used_citations"] += 1
            source_identity_correct = source_ok and _source_identity_is_correct(citation, case)
            page_correct = _page_is_correct(citation, case)
            machine_anchor_correct = _machine_anchor_is_correct(citation, case, require_quote=require_quote)
            if source_identity_correct:
                counts["correct_source_identities"] += 1
            if page_correct:
                counts["correct_page_locators"] += 1
            if machine_anchor_correct:
                counts["correct_machine_anchors"] += 1
            key = citation.citation_id
            acceptable = _citation_is_acceptable(citation, case, require_quote=require_quote)
            if (
                used_ids[key] != 1 or retrieved_ids[key] != 1
                or not _matches_retrieval(citation, retrieved_by_id[key])
            ):
                citation_errors.append(f"invalid_citation: {key} must resolve to one matching retrieval")
            elif source_identity_correct:
                if citation.evidence_level == "full_text" and citation.evidence_verified:
                    verified_full_text_ids.add(key)
                if acceptable:
                    counts["correct_citations"] += 1
                    valid_ids.add(key)
            if not acceptable:
                citation_errors.extend(_citation_errors(citation, case, require_quote=require_quote))
            if _citation_is_locatable(citation):
                counts["locatable_citations"] += 1
            predicted_semantic = citation.semantic_locator
            if case.semantic_locator is not None and predicted_semantic is not None:
                counts["semantic_locator_attempts"] += 1
                counts[f"{case.semantic_locator.kind}_locator_attempts"] += 1
                if _semantic_locator_is_correct(citation, case):
                    counts["correct_semantic_locators"] += 1
                    counts[f"correct_{case.semantic_locator.kind}_locators"] += 1

        errors.extend(dict.fromkeys(citation_errors))
        counts["page_locator_attempts"] += len(prediction.used_citations)
        counts["source_identity_attempts"] += len(prediction.used_citations)
        counts["machine_anchor_attempts"] += len(prediction.used_citations)
        if case.answerable and valid_ids:
            counts["citation_recall_hits"] += 1

        # Only supported claims are published by the RAG renderer. A withheld
        # candidate is diagnostic, not a statement in the answer or a citation.
        published = [claim for claim in prediction.claims if claim.status == "supported"]
        withheld = len(prediction.claims) - len(published)
        counts["withheld_claims"] += withheld
        body, rendered = _published_body(prediction, published)
        refusal = prediction.refused or prediction.answer_kind == "no_answer"
        consistent_kind = prediction.answer_kind is None or (
            prediction.refused == (prediction.answer_kind == "no_answer")
        )
        valid_shape = consistent_kind and (
            not body and not published and not used_by_id if refusal else bool(body)
        )
        if require_quote:
            valid_shape &= prediction.answer_kind is not None and "answer" in prediction.model_fields_set
            valid_shape &= rendered and source_ok
            if runtime and "no_reliable_hit" in {runtime.retrieval_status, runtime.answer_status}:
                valid_shape &= refusal
        if not valid_shape:
            counts["invalid_predictions"] += 1
            errors.append("invalid_prediction: missing or inconsistent answer, source, flags or published claims")
        else:
            counts["predicted_refusals" if refusal else "predicted_answers"] += 1

        comparisons, complete = _claim_comparisons(case, published)
        refs = {key for claim in published for key in claim.citation_ids}
        all_bound = bool(published) and set(used_by_id) == refs == valid_ids
        if set(used_by_id) - refs:
            errors.append("unbound_citation: used citations were not attached to published claims")
        if not complete:
            errors.append("missing_required_fact: published claims omit required facts")
        content_ok = True
        conflicts = []
        for claim, comparison in zip(published, comparisons):
            counts["claims"] += 1
            ids = set(claim.citation_ids)
            missing_ids = ids - valid_ids
            binding_ok = bool(ids) and not missing_ids and claim.evidence_level == case.evidence_level
            if require_quote and binding_ok:
                checksum = evidence_excerpt_checksum(claim.statement)
                binding_ok = claim.method == "exact_quote" and all(
                    used_by_id[key].machine_locator.evidence_excerpt_hash == checksum for key in ids
                )
                if not binding_ok:
                    errors.append("quote_mismatch: statement is not the selected source excerpt")
            all_bound &= binding_ok
            if not binding_ok:
                errors.append("invalid_citation: claim has missing, unverified or mismatched evidence "
                              + ", ".join(sorted(missing_ids)))

            reasons = _conflicts(case, claim.statement, comparison)
            conflicts.extend(reasons)
            supported = claim.method in _TRUSTED_SUPPORT_METHODS
            if not supported:
                errors.append("unsupported_claim: support method does not establish direct evidence")
            if not comparison.correct_without_citation:
                errors.append("unsupported_claim: statement fails the deterministic answer expectation")
                errors.extend(comparison.reasons)
            correct = supported and comparison.correct_without_citation and not reasons
            content_ok &= correct
            counts["correct_claims" if correct and binding_ok else "unsupported_claims"] += 1
            counts["evidence_assertions"] += 1
            if _evidence_false_positive(
                predicted_level=claim.evidence_level,
                evidence_verified=bool(ids) and ids <= verified_full_text_ids,
                gold_level=case.evidence_level,
            ):
                counts["evidence_false_positives"] += 1
                errors.append("evidence_level_false_positive: predicted level lacks verified evidence")

        if case.answerable and not refusal and not published:
            errors.append("unsupported_answer: non-refusal output has no published claims")

        # Never select the best claim. A production rendering is exactly the
        # published statements above. A separate plain-text body must also pass.
        dimensions = list(comparisons) if case.answerable else []
        if not rendered or not dimensions or refusal:
            body_comparison = compare_answer_expectation(
                case.answer_expectation, body, expected_reference=case.gold_claim,
                refused=prediction.refused, answer_kind=prediction.answer_kind or "",
                has_supported_claim=bool(published),
            )
            dimensions.append(body_comparison)
            errors.extend(body_comparison.reasons)
            if case.answerable and body:
                conflicts.extend(_conflicts(case, body, body_comparison))
        if not rendered and body and published:
            # A malformed/modified envelope cannot borrow the valid claim IDs.
            if re.search(r"\[[^\[\]\n]+\]", body) and case.answer_expectation.comparator != "unordered_set":
                all_bound = False
                errors.append("invalid_citation: inline references disagree with the published claims")
            if any(
                c.status != "supported" and _normalize_text(c.statement) in _normalize_text(body)
                for c in prediction.claims
            ):
                content_ok = False
                errors.append("unverified_answer: withheld candidate appears in the answer body")
        if case.contradiction_claims or conflicts:
            counts["contradiction_opportunities"] += 1
            if conflicts:
                counts["contradiction_escapes"] += 1
                errors.extend(conflicts)

        format_valid = valid_shape and all(item.answer_format_valid for item in dimensions)
        value_correct = complete and all(item.answer_value_correct for item in dimensions)
        unit_correct = all(item.answer_unit_correct for item in dimensions)
        unit_applicable = case.answerable and case.answer_expectation.comparator in {
            "numeric", "numeric_with_unit", "required_fact_slots",
        } and (
            bool(case.answer_expectation.expected_unit)
            or any(fact.unit for fact in measurements(case.gold_claim))
        )
        if unit_applicable and (refusal or not body):
            unit_correct = False
        conditions_correct = all(item.required_conditions_correct for item in dimensions)
        if case.answerable:
            counts["citation_binding_attempts"] += 1
            counts["correct_citation_bindings"] += int(all_bound)
        final = (
            source_ok and format_valid and value_correct and unit_correct and conditions_correct
            and content_ok and not conflicts and (all_bound if case.answerable else refusal)
        )
        counts["answer_dimension_attempts"] += 1
        counts["valid_answer_formats"] += int(format_valid)
        counts["correct_answer_values"] += int(value_correct)
        if unit_applicable:
            counts["answer_unit_attempts"] += 1
            counts["correct_answer_units"] += int(unit_correct)
        counts["correct_required_conditions"] += int(conditions_correct)
        counts["correct_final_answers"] += int(final)
        if final:
            counts["correct_answers" if case.answerable else "correct_refusals"] += 1

        result.update(
            predicted_refusal=refusal if valid_shape else None, gold_rank=rank,
            published_claim_count=len(published), withheld_claim_count=withheld,
            answer_format_valid=format_valid, answer_value_correct=value_correct,
            answer_unit_correct=unit_correct if unit_applicable else None,
            required_conditions_correct=conditions_correct,
            citation_binding_correct=all_bound if case.answerable else None,
            final_answer_correct=final, answer_correct=final,
            errors=list(dict.fromkeys(errors)),
        )

    # End-to-end recall includes every labeled opportunity. Precision and
    # answer-quality dimensions use only observed outputs, never placeholders.
    answerable = counts["answerable_cases"]
    attempts = counts["answer_dimension_attempts"]
    ratios = {
        f"recall_at_{recall_k}": (counts["recall_hits"], answerable),
        "mrr": (counts["reciprocal_rank_micros"] / 1_000_000, answerable),
        "citation_precision": (counts["correct_citations"], counts["used_citations"]),
        "citation_recall": (counts["citation_recall_hits"], answerable),
        "citation_locatability": (counts["locatable_citations"], counts["used_citations"]),
        "answer_format_valid": (counts["valid_answer_formats"], attempts),
        "answer_value_correct": (counts["correct_answer_values"], attempts),
        "answer_unit_correct": (counts["correct_answer_units"], counts["answer_unit_attempts"]),
        "required_conditions_correct": (counts["correct_required_conditions"], attempts),
        "citation_binding_correct": (counts["correct_citation_bindings"], counts["citation_binding_attempts"]),
        "final_answer_correct": (counts["correct_final_answers"], attempts),
        "answer_precision": (counts["correct_answers"], counts["predicted_answers"]),
        "answer_recall": (counts["correct_answers"], answerable),
        "refusal_precision": (counts["correct_refusals"], counts["predicted_refusals"]),
        "refusal_recall": (counts["correct_refusals"], counts["refusal_cases"]),
        "contradiction_escape_rate": (counts["contradiction_escapes"], counts["contradiction_opportunities"]),
        "evidence_level_false_positive_rate": (counts["evidence_false_positives"], counts["evidence_assertions"]),
        "unsupported_claim_rate": (counts["unsupported_claims"], counts["claims"]),
        "source_identity_accuracy": (counts["correct_source_identities"], counts["source_identity_attempts"]),
        "machine_anchor_accuracy": (counts["correct_machine_anchors"], counts["machine_anchor_attempts"]),
    }
    for kind in ("page", "semantic", "paragraph", "table", "figure"):
        ratios[f"{kind}_locator_accuracy"] = (
            counts[f"correct_{kind}_locators"], counts[f"{kind}_locator_attempts"],
        )
    return {
        "metrics": {key: _optional_ratio(*ratio) for key, ratio in ratios.items()},
        "metric_denominators": {key: ratio[1] for key, ratio in ratios.items()},
        "counts": dict(sorted(counts.items())),
        "cases": case_results,
    }


def _grouped_metrics(
    cases: list[RealPaperEvaluationCase],
    prediction_map: dict[str, RealPaperCasePrediction],
    *,
    key,
    recall_k: int,
    trusted_system_run: bool,
) -> dict[str, Any]:
    groups: dict[str, list[RealPaperEvaluationCase]] = {}
    for case in cases:
        groups.setdefault(str(key(case)), []).append(case)
    results = {}
    for group, group_cases in sorted(groups.items()):
        summary = _evaluate_cases(
            group_cases, prediction_map, recall_k=recall_k,
            trusted_system_run=trusted_system_run,
        )
        results[group] = {
            "case_count": len(group_cases),
            "metrics": summary["metrics"],
            "metric_denominators": summary["metric_denominators"],
        }
    return results


def _citation_is_acceptable(
    citation: PredictedCitation,
    case: RealPaperEvaluationCase,
    *,
    require_quote: bool = False,
) -> bool:
    return (
        _source_identity_is_correct(citation, case)
        and _page_is_correct(citation, case)
        and _machine_anchor_is_correct(citation, case, require_quote=require_quote)
        and _normalize_section(citation.section) == case.normalized_section
        and (citation.semantic_locator is None or _semantic_locator_is_correct(citation, case))
        and citation.evidence_level == case.evidence_level
        and (citation.evidence_level != "full_text" or citation.evidence_verified)
    )


def _citation_errors(
    citation: PredictedCitation,
    case: RealPaperEvaluationCase,
    *,
    require_quote: bool = False,
) -> list[str]:
    errors: list[str] = []
    if citation.project_id != case.project_id:
        errors.append(
            f"cross_project_citation: expected {case.project_id}, got {citation.project_id}"
        )
    if citation.paper_id != case.paper_id:
        errors.append(
            f"wrong_paper: expected {case.paper_id}, got {citation.paper_id}"
        )
    if citation.evidence_level != case.evidence_level:
        errors.append(f"wrong_evidence_level: expected {case.evidence_level}, got {citation.evidence_level}")
    if citation.evidence_level == "full_text" and not citation.evidence_verified:
        errors.append(f"unverified_full_text: {citation.citation_id}")
    machine = citation.machine_locator
    if machine is None:
        errors.append("missing_machine_locator: runtime citation has no source anchor")
    else:
        if machine.paper_id != case.paper_id:
            errors.append(
                f"wrong_machine_paper: expected {case.paper_id}, got {machine.paper_id}"
            )
        if machine.paper_version != case.paper_version:
            errors.append(
                "wrong_source_version: expected "
                f"{case.paper_version}, got {machine.paper_version}"
            )
        if machine.source_hash != case.source_hash:
            errors.append(
                f"wrong_source_hash: expected {case.source_hash}, got {machine.source_hash}"
            )
    if citation.page != case.page or (machine and machine.page != case.page):
        errors.append(f"wrong_page: expected {case.page}, got {citation.page}")
    if _normalize_section(citation.section) != case.normalized_section:
        errors.append(
            "wrong_section: expected "
            f"{case.normalized_section}, got {citation.section or '(missing)'}"
        )
    if not _machine_anchor_is_correct(citation, case, require_quote=require_quote):
        if any(anchor.status == "verified" for anchor in case.acceptable_source_anchors):
            errors.append("wrong_machine_anchor: chunk/excerpt hash is not approved")
        else:
            errors.append("machine_anchor_pending: no verified source anchor is labelled")
    if citation.semantic_locator is not None and not _semantic_locator_is_correct(
        citation,
        case,
    ):
        expected = case.semantic_locator
        errors.append(
            "wrong_semantic_locator: expected "
            + (expected.value if expected is not None else "none")
        )
    return errors


def _citation_is_locatable(citation: PredictedCitation) -> bool:
    machine = citation.machine_locator
    return bool(
        machine
        and machine.page
        and machine.normalized_section.strip()
        and (machine.chunk_hash or machine.evidence_excerpt_hash)
    )


def _page_is_correct(citation: PredictedCitation, case: RealPaperEvaluationCase) -> bool:
    return bool(
        citation.page == case.page
        and citation.machine_locator is not None
        and citation.machine_locator.page == case.page
    )


def _source_identity_is_correct(
    citation: PredictedCitation,
    case: RealPaperEvaluationCase,
) -> bool:
    machine = citation.machine_locator
    return bool(
        citation.project_id == case.project_id
        and citation.paper_id == case.paper_id
        and machine
        and machine.paper_id == case.paper_id
        and machine.paper_version == case.paper_version
        and machine.source_hash == case.source_hash
    )


def _machine_anchor_is_correct(
    citation: PredictedCitation,
    case: RealPaperEvaluationCase,
    *,
    require_quote: bool = False,
) -> bool:
    machine = citation.machine_locator
    if machine is None:
        return False
    for anchor in case.acceptable_source_anchors:
        if anchor.status != "verified":
            continue
        identity_matches = (
            anchor.paper_id == machine.paper_id == case.paper_id
            and anchor.paper_version == machine.paper_version == case.paper_version
            and anchor.source_hash == machine.source_hash == case.source_hash
            and anchor.page == machine.page == case.page
            and machine.normalized_section == case.normalized_section
            and (
                not anchor.normalized_section
                or anchor.normalized_section == machine.normalized_section
            )
        )
        chunk_matches = bool(
            anchor.chunk_hash
            and machine.chunk_hash
            and anchor.chunk_hash == machine.chunk_hash
        )
        excerpt_matches = bool(
            anchor.evidence_excerpt_hash
            and machine.evidence_excerpt_hash
            and anchor.evidence_excerpt_hash == machine.evidence_excerpt_hash
        )
        # Excerpt-only anchors remain readable. A known block identity cannot
        # be overruled by a matching short excerpt elsewhere on the same page.
        if require_quote and anchor.evidence_excerpt_hash and not excerpt_matches:
            continue
        if identity_matches and (chunk_matches if anchor.chunk_hash else excerpt_matches):
            return True
    return False


def _semantic_locator_is_correct(
    citation: PredictedCitation,
    case: RealPaperEvaluationCase,
) -> bool:
    predicted = citation.semantic_locator
    expected = case.semantic_locator
    if predicted is None or expected is None:
        return False
    if predicted.kind != expected.kind:
        return False
    if _normalize_text(predicted.value) != _normalize_text(expected.value):
        return False
    for field in ("paragraph", "table", "figure", "equation"):
        expected_value = str(getattr(expected, field) or "")
        if expected_value and _normalize_text(str(getattr(predicted, field) or "")) != _normalize_text(
            expected_value
        ):
            return False
    if expected.page is not None and predicted.page != expected.page:
        return False
    if expected.section and _normalize_section(predicted.section) != _normalize_section(
        expected.section
    ):
        return False
    return True


def _evidence_false_positive(
    *,
    predicted_level: str,
    evidence_verified: bool,
    gold_level: str,
) -> bool:
    if _EVIDENCE_RANK[predicted_level] > _EVIDENCE_RANK[gold_level]:
        return True
    return predicted_level == "full_text" and not evidence_verified


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().casefold())


def _normalize_section(value: str) -> str:
    return re.sub(r"[^a-z0-9\u3400-\u9fff]+", " ", value.casefold()).strip()


def _optional_ratio(numerator: float, denominator: float) -> float | None:
    return round(float(numerator) / denominator, 6) if denominator else None


def render_real_paper_markdown(report: dict[str, Any]) -> str:
    metrics = report.get("metrics") or {}
    lines = [
        "# ScholarFlow Real-Paper RAG Evaluation",
        "",
        f"- Dataset: `{report.get('dataset_id', '')}`",
        f"- Tier: `{report.get('evaluation_tier', '')}`",
        f"- Review status: `{report.get('review_status', '')}`",
        f"- Prediction source: `{report.get('prediction_source', '')}`",
        f"- Cases: {report.get('case_count', 0)}",
        "",
        "> " + str(report.get("interpretation") or ""),
        "",
        "## Metrics",
        "",
        "| Metric | Value | Denominator |",
        "| --- | ---: | ---: |",
    ]
    for key, value in metrics.items():
        denominator = report.get("metric_denominators", {}).get(key, "unknown")
        lines.append(f"| `{key}` | {value if value is not None else 'null'} | {denominator} |")
    lines.extend(
        [
            "",
            "## Evaluation boundary",
            "",
            (
                "可选专家数据已通过项目定义的人工审核流程，但指标仍不等于论文结论真实。"
                if report.get("evaluation_tier") == "expert_labelled"
                else "开发案例通过固定来源的确定性校验；指标只用于开发回归，不代表真实科研准确率。"
                if report.get("evaluation_tier") == "development_benchmark"
                else "Legacy 数据只用于兼容性检查，尚未通过开发来源校验。"
            ),
            "",
            "## Case diagnostics",
            "",
        ]
    )
    for case in report.get("cases") or []:
        errors = case.get("errors") or []
        lines.append(
            f"- `{case.get('case_id', '')}`: "
            f"rank={case.get('gold_rank', 0)}, answer_correct={case.get('answer_correct', False)}; "
            + ("; ".join(errors) if errors else "no deterministic contract error")
        )
    return "\n".join(lines).rstrip() + "\n"


def write_real_paper_report(report: dict[str, Any], output_dir: Path) -> dict[str, Path]:
    resolved = output_dir.resolve()
    if not str(resolved).startswith("/private/tmp/"):
        raise ValueError("real-paper evaluation reports must be written under /private/tmp")
    resolved.mkdir(parents=True, exist_ok=True)
    json_path = resolved / "real-paper-evaluation.json"
    markdown_path = resolved / "real-paper-evaluation.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(render_real_paper_markdown(report), encoding="utf-8")
    return {"json": json_path, "markdown": markdown_path}
