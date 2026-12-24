"""Deterministic paragraph candidates. No predictions, model calls or system scores."""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from itertools import zip_longest
from pathlib import Path

from scholarflow_api.rag_index import parse_located_text_blocks
from scholarflow_api.real_paper_candidates import discover_candidates
from scholarflow_api.real_paper_dataset import (
    REAL_PAPER_DATASET_SCHEMA_VERSION, RealPaperDataset, RealPaperEvaluationCase,
    ResourceGeneration, _norm_question, duplicate_question, evidence_excerpt_checksum,
)
from scholarflow_api.real_paper_sources import RealPaperResource, SourceError, fixed_source, read_manifest
from scholarflow_api.real_paper_splits import assign_splits, work_groups


RULE_VERSION = "paragraph.v1"
SPLIT_SEED = "real-paper.v1"


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode()).hexdigest()


def _candidate(resource: RealPaperResource, draft: dict, work_id: str) -> RealPaperEvaluationCase:
    payload = dict(draft)
    rule = payload.pop("rule")
    payload.pop("language")  # Coverage is inferred from the actual question.
    page, section = payload["page"], payload["normalized_section"]
    case_id = "pdf-" + digest([RULE_VERSION, resource.paper_id, resource.sha256.lower(), rule, payload])[:32]
    locator = dict(kind="paragraph", value=f"p.{page} {section}"[:240], page=page, section=section)
    identity = dict(paper_id=resource.paper_id, paper_version=resource.version, source_hash=resource.sha256.lower())
    positive = payload["answerability"] == "answerable"
    return RealPaperEvaluationCase(
        **identity, **payload, case_id=case_id, project_id="offline-" + digest(resource.paper_id)[:24],
        title=resource.title, source_url=resource.source_url, source_page_count=resource.page_count,
        work_id=work_id, generation_rule=rule, domain=resource.domain.strip() or "unspecified",
        evidence_level="full_text", evidence_locator=locator,
        evidence_excerpt_hash=evidence_excerpt_checksum(payload["evidence_excerpt"]),
        acceptable_citations=[dict(**identity, citation_id=case_id, page=page, section=section,
                                   locator=locator)] if positive else [],
        direct_support_found=positive, contradiction_notes=[], split="train",
    )

def discover_for_source(
    resource: RealPaperResource, text: str, work_id: str,
) -> tuple[list[RealPaperEvaluationCase], dict[str, int]]:
    drafts, excluded = discover_candidates(parse_located_text_blocks(text))
    return [_candidate(resource, draft, work_id) for draft in drafts], excluded


def frozen_label_matches(case: RealPaperEvaluationCase, original: RealPaperEvaluationCase | None) -> bool:
    if original is None:
        return False
    # Split membership is checked at the dataset boundary. Validation can only
    # change status, its diagnostics and the newly verified machine anchors.
    ignore = {"split", "development_status", "validation_errors", "acceptable_source_anchors"}
    return case.model_dump(exclude=ignore) == original.model_dump(exclude=ignore)


def frozen_dataset_id(manifest_digest: str, target: int, cases: list[RealPaperEvaluationCase]) -> str:
    return "fixed-pdf-" + digest([RULE_VERSION, SPLIT_SEED, manifest_digest, target,
                                  [(case.case_id, case.split) for case in cases]])[:24]


def generate_dataset(resources_path: Path, target: int) -> RealPaperDataset:
    if not 50 <= target <= 100:
        raise ValueError("target must be between 50 and 100")
    manifest = read_manifest(resources_path)
    resources = sorted(manifest.resources, key=lambda row: row.paper_id)
    public_identity = [
        resource.model_dump(exclude={"local_path", "cache_identifier", "aliases"})
        | {"aliases": sorted(resource.aliases)}
        for resource in resources
    ]
    manifest_digest = digest(public_identity)
    groups = work_groups(resources)
    batches = []
    records = {}
    for resource in resources:
        paper_id = resource.paper_id
        record = records[paper_id] = ResourceGeneration(paper_id=paper_id, status="parsed")
        try:
            source = fixed_source(resource, resources_path, manifest.cache_root)
        except SourceError as error:
            record.status = error.reason
            continue
        cases, excluded = discover_for_source(resource, source.text, groups[paper_id])
        record.discovered = len(cases)
        record.excluded = excluded
        if cases:
            batches.append(cases)
        else:
            record.status = "no_candidates"

    # Round-robin papers before the cap; don't let the first long PDF consume the set.
    selected = []
    questions = []
    for batch in zip_longest(*batches):
        for candidate in batch:
            if candidate is None:
                continue
            question = _norm_question(candidate.question)
            if len(selected) == target:
                reason = "target_limit"
            elif any(duplicate_question(other, question) for other in questions):
                reason = "duplicate_question"
            else:
                selected.append(candidate)
                questions.append(question)
                continue
            counts = records[candidate.paper_id].excluded
            counts[reason] = counts.get(reason, 0) + 1
    splits = assign_splits(selected, resources, seed=SPLIT_SEED)
    for case in selected:
        case.split = splits[case.paper_id]
    totals = Counter()
    for record in records.values():
        totals.update(record.excluded)
    return RealPaperDataset(
        schema_version=REAL_PAPER_DATASET_SCHEMA_VERSION,
        dataset_id=frozen_dataset_id(manifest_digest, target, selected),
        evaluation_tier="development_benchmark", target_case_count=target,
        description="Frozen local PDF candidates. Only current source-validated cases can be scored.",
        generation=dict(rule_version=RULE_VERSION, split_seed=SPLIT_SEED,
                        manifest_digest=manifest_digest, resources=list(records.values()), excluded=dict(totals)),
        cases=selected,
    )
