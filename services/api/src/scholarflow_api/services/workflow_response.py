from __future__ import annotations

from scholarflow_api.api_helpers import artifact_ref
from scholarflow_api.literature import LOW_RECALL_THRESHOLD
from scholarflow_api.schemas import ArtifactRef, WorkflowStepState


def make_artifact_refs(artifacts: list[dict]) -> list[ArtifactRef]:
    return [ArtifactRef.model_validate(artifact_ref(artifact)) for artifact in artifacts]


def workflow_step_state(
    step_id: str,
    status: str,
    label: str,
    summary: str,
    updated_at: str,
    *,
    warnings: list[str] | None = None,
    errors: list[str] | None = None,
    artifacts: list[dict] | None = None,
) -> WorkflowStepState:
    return WorkflowStepState(
        step_id=step_id,
        status=status,  # type: ignore[arg-type]
        label=label,
        summary=summary,
        warnings=warnings or [],
        errors=errors or [],
        artifact_refs=make_artifact_refs(artifacts or []),
        updated_at=updated_at,
    )


def literature_step_status(
    paper_count: int, errors: list[str], relevance_coverage: dict[str, int] | None = None,
) -> str:
    coverage = relevance_coverage or {}
    if paper_count <= 0:
        return "error" if errors else "blocked"
    if (errors or coverage.get("off_topic_count", 0) > 0
            or coverage.get("weak_match_count", 0) > 0
            or coverage.get("returned_count", paper_count) < LOW_RECALL_THRESHOLD):
        return "partial"
    return "complete"


def direction_step_status(review_status: str, round_read_count: int) -> str:
    if review_status == "blocked":
        return "blocked"
    if review_status == "partial" or round_read_count < 5:
        return "partial"
    return "complete"


def memory_step_status(hit_count: int, warnings: list[str]) -> str:
    if hit_count <= 0:
        return "partial" if warnings else "blocked"
    return "partial" if warnings else "complete"


def experiment_step_status(status: str) -> str:
    return {"ready": "complete", "partial": "partial"}.get(status, "blocked")


def gap_evidence_summary(quality: dict) -> str:
    return (
        f"独立作品 {quality.get('independent_work_count', '待核对')} 项，"
        f"冲突组 {quality.get('conflicted_gap_group_count', '待核对')} 个。"
    )


def missing_execution_fields(details: dict[str, dict[str, str]]) -> list[str]:
    return [name for name, item in details.items() if item.get("status") not in {"ready", "not_required"}]


def unique_strings(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        normalized = value.strip()
        key = normalized.lower()
        if not normalized or key in seen:
            continue
        seen.add(key)
        result.append(normalized)
    return result
