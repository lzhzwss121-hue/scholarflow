from __future__ import annotations

import json
import time
from typing import Any

from fastapi import HTTPException

from scholarflow_api.agent_core import (
    AgentActionDecision,
    AgentBudgets,
    BOUNDED_AGENT_LABEL,
    ToolContext,
    ToolResult,
    PlanRevisionCandidate,
    validate_tool_arguments,
    get_model_provider,
    qualify_tool_result,
    sanitize_agent_payload,
    validate_workflow_plan,
)
from scholarflow_api.agent_search_scope import unresolved_measurements
from scholarflow_api.api_helpers import (
    artifact_ref,
    build_warning_summary_metrics,
    collect_agent_summary_metrics,
    fetch_project_dict,
    infer_agent_paper_count,
    infer_tool_summary_metrics,
    mark_plan_step_by_id,
    output_summary,
)
from scholarflow_api.database import get_connection, utc_now
from scholarflow_api.jobs.models import DurableJob, JobCancelled, LeaseLost
from scholarflow_api.jobs.repository import cancel_job, enqueue_job
from scholarflow_api.literature import LOW_RECALL_THRESHOLD
from scholarflow_api.repositories.agent_run_repository import (
    agent_cancellation_requested,
    fetch_agent_run,
    insert_model_call_audit,
    mark_agent_run_running,
    request_agent_cancellation,
    update_agent_plan,
    update_agent_run_progress,
    update_project_stage,
)
from scholarflow_api.repositories.plan_revision_repository import (
    insert_plan_revision,
)
from scholarflow_api.repositories.tool_event_repository import insert_tool_event
from scholarflow_api.schemas import (
    AgentExecuteRequest,
    AgentExecuteResponse,
    AgentRunStatusResponse,
    Artifact,
    ArtifactRef,
    WorkflowStepState,
)
from scholarflow_api.services.agent_plan_service import (
    ensure_real_project_for_agent,
)
from scholarflow_api.services.agent_tool_service import (
    build_agent_tool_registry,
)
from scholarflow_api.services import agent_search_attempts as searches
from scholarflow_api.services.agent_report_service import (
    publish_report, report_row, resolve_report, saved_report_id,
)
from scholarflow_api.services.plan_revision_service import (
    apply_accepted_plan_revision,
    build_plan_revision,
    deterministic_revision_candidate,
    remaining_plan_steps,
)
from scholarflow_api.services.workflow_response import experiment_step_status, gap_evidence_summary


TERMINAL_AGENT_RUN_STATUSES = {
    "completed",
    "completed_with_warnings",
    "partial",
    "failed",
    "cancelled",
}


def make_artifact_refs(artifacts: list[dict]) -> list[ArtifactRef]:
    return [
        ArtifactRef.model_validate(artifact_ref(artifact))
        for artifact in artifacts
    ]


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
    paper_count: int,
    errors: list[str],
    relevance_coverage: dict[str, int] | None = None,
) -> str:
    coverage = relevance_coverage or {}
    if paper_count <= 0:
        return "error" if errors else "blocked"
    if (
        coverage.get("off_topic_count", 0) > 0
        or coverage.get("weak_match_count", 0) > 0
    ):
        return "partial"
    if coverage.get("returned_count", paper_count) < LOW_RECALL_THRESHOLD:
        return "partial"
    if any(error.startswith("low_recall:") for error in errors):
        return "partial"
    if errors:
        return "partial"
    return "complete"


def direction_step_status(
    review_status: str,
    round_read_count: int,
) -> str:
    if review_status == "blocked":
        return "blocked"
    if review_status == "partial" or round_read_count < 5:
        return "partial"
    return "complete"


def memory_step_status(hit_count: int, warnings: list[str]) -> str:
    if hit_count <= 0:
        return "partial" if warnings else "blocked"
    return "partial" if warnings else "complete"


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


def agent_run_summary(
    plan: dict,
    outputs: dict[str, object] | None,
    paper_count: int,
    artifacts: list[dict] | None = None,
) -> dict[str, object]:
    outputs = outputs or {}
    artifacts = artifacts or []
    warnings: list[str] = []

    literature_output = outputs.get("literature_search")
    if isinstance(literature_output, dict):
        for error in literature_output.get("errors", []) or []:
            warnings.append(f"degraded retrieval: {error}")
        coverage = (
            literature_output.get("relevance_coverage")
            if isinstance(
                literature_output.get("relevance_coverage"),
                dict,
            )
            else {}
        )
        if coverage:
            off_topic_count = int(
                coverage.get("off_topic_count") or 0
            )
            weak_count = int(
                coverage.get("weak_match_count") or 0
            )
            returned_count = int(
                coverage.get("returned_count") or paper_count
            )
            if off_topic_count or weak_count:
                warnings.append(
                    "Paper Table partial: filtered "
                    f"weak={weak_count}, off-topic={off_topic_count}."
                )
            if returned_count < LOW_RECALL_THRESHOLD:
                warnings.append(
                    f"Paper Table partial: only {returned_count} "
                    "returned papers."
                )

    direction_output = outputs.get("direction_review")
    if isinstance(direction_output, dict):
        review_status = str(
            direction_output.get("review_status") or ""
        )
        if review_status and review_status != "complete":
            warnings.append(
                "Direction Review "
                f"{review_status}: relevant_read_count="
                f"{direction_output.get('relevant_read_count', 0)}."
            )
        for error in direction_output.get("errors", []) or []:
            warnings.append(f"Direction Review warning: {error}")

    memory_output = outputs.get("research_memory_query")
    if isinstance(memory_output, dict):
        for warning in memory_output.get("warnings", []) or []:
            warnings.append(f"Paper Memory warning: {warning}")

    decision_output = outputs.get("research_decision")
    if isinstance(decision_output, dict):
        decision_status = str(
            decision_output.get("decision_status") or ""
        )
        if decision_status and decision_status != "complete":
            warnings.append(
                f"Gap Board {decision_status}: "
                "evidence quality is insufficient."
            )
        if decision_output.get("experiment_status") == "blocked":
            warnings.append(
                "Experiment Plan blocked: missing reproducible anchor or unmet hard constraint."
            )
        elif decision_output.get("experiment_status") == "partial":
            warnings.append(
                "Experiment Plan partial: research anchors exist "
                "but execution conditions remain unknown."
            )
        missing = decision_output.get("missing_execution_fields")
        if missing:
            warnings.append("Experiment Plan 缺项：" + "、".join(missing))
        for warning in decision_output.get("warnings", []) or []:
            warnings.append(f"Research Decision warning: {warning}")

    for step in plan.get("steps", []) or []:
        metrics = step.get("metrics") if isinstance(step, dict) else {}
        if isinstance(metrics, dict) and metrics.get("warning_count"):
            tool = (
                step.get("tool", "tool")
                if isinstance(step, dict)
                else "tool"
            )
            warnings.append(
                f"{tool} reported {metrics.get('warning_count')} warnings."
            )

    warnings = unique_strings(warnings)
    run_status = "completed_with_warnings" if warnings else "completed"
    if any("blocked" in warning.lower() for warning in warnings):
        run_status = "partial"

    summary = (
        "completed"
        if run_status == "completed"
        else (
            f"{run_status}: {len(warnings)} warning(s); "
            f"latest artifact count={len(artifacts)}."
        )
    )
    return {
        "status": run_status,
        "summary": summary,
        "warnings": warnings,
        "artifact_refs": make_artifact_refs(artifacts),
    }


def _search_status(output: dict, default: str) -> str:
    status = (output.get("search_trace") or {}).get("status")
    return {"empty": "blocked", "partial": "partial", "blocked": "blocked", "failed": "error"}.get(status, default)


def _search_unavailable_step(
    steps: list[WorkflowStepState], output: dict, step_id: str, label: str, updated_at: str,
) -> bool:
    trace = output.get("search_trace") or {}
    if trace.get("status") not in {"failed", "blocked"}:
        return False
    reason = trace["reason"]
    steps.append(workflow_step_state(
        step_id, _search_status(output, "blocked"), label, reason, updated_at,
        errors=[reason] if trace["status"] == "failed" else [],
    ))
    return True


def agent_workflow_steps(
    outputs: dict[str, object] | None,
    artifacts: list[dict] | None,
    updated_at: str,
) -> list[WorkflowStepState]:
    outputs = outputs or {}
    artifacts = artifacts or []
    steps: list[WorkflowStepState] = []

    literature_output = outputs.get("literature_search")
    if isinstance(literature_output, dict) and not _search_unavailable_step(
        steps, literature_output, "paper-table", "Paper Table", updated_at,
    ):
        count = int(literature_output.get("paper_count", len(literature_output.get("papers") or [])))
        errors = [
            str(error)
            for error in literature_output.get("errors", []) or []
        ]
        coverage = (
            literature_output.get("relevance_coverage")
            if isinstance(
                literature_output.get("relevance_coverage"),
                dict,
            )
            else {}
        )
        artifact = (
            literature_output.get("artifact")
            if isinstance(literature_output.get("artifact"), dict)
            else None
        )
        steps.append(
            workflow_step_state(
                step_id="paper-table",
                status=_search_status(literature_output, literature_step_status(count, errors, coverage)),
                label="Paper Table",
                summary=(
                    f"{coverage.get('candidate_count', count)} "
                    "candidates / "
                    f"{coverage.get('eligible_count', coverage.get('returned_count', count))} "
                    "eligible / "
                    f"{coverage.get('returned_count', count)} "
                    "returned / "
                    f"{coverage.get('truncated_count', 0)} truncated / "
                    f"{coverage.get('off_topic_count', 0)} "
                    "off-topic filtered"
                ),
                warnings=[
                    f"degraded retrieval: {error}"
                    for error in errors
                ],
                updated_at=updated_at,
                artifacts=literature_output.get("artifacts") or ([artifact] if artifact else []),
            )
        )

    direction_output = outputs.get("direction_review")
    if isinstance(direction_output, dict) and not _search_unavailable_step(
        steps, direction_output, "direction-review", "Direction Review", updated_at,
    ):
        review_status = str(
            direction_output.get("review_status") or "partial"
        )
        round_read_count = int(
            direction_output.get("paper_count")
            or direction_output.get("round_read_count")
            or 0
        )
        direction_artifacts = [
            item
            for item in direction_output.get("artifacts", []) or []
            if isinstance(item, dict)
        ]
        steps.append(
            workflow_step_state(
                step_id="direction-review",
                status=_search_status(direction_output, direction_step_status(review_status, round_read_count)),
                label="Direction Review",
                summary=(
                    f"{review_status}: "
                    f"{direction_output.get('relevant_read_count', round_read_count)} "
                    "strong/medium readings; "
                    f"off-topic={direction_output.get('off_topic_count', 0)}"
                ),
                warnings=[
                    str(error)
                    for error in direction_output.get("errors", []) or []
                ],
                updated_at=updated_at,
                artifacts=direction_artifacts[:3],
            )
        )

    memory_output = outputs.get("research_memory_query")
    if isinstance(memory_output, dict):
        warnings = [
            str(warning)
            for warning in memory_output.get("warnings", []) or []
        ]
        artifact = (
            memory_output.get("artifact")
            if isinstance(memory_output.get("artifact"), dict)
            else None
        )
        hit_count = int(
            memory_output.get("hit_count")
            or memory_output.get("memory_hit_count")
            or 0
        )
        raw_count = int(memory_output.get("raw_chunk_count") or 0)
        answer_status = memory_output.get("answer_status")
        if answer_status not in {"complete", "partial", "blocked"}:
            answer_status = memory_step_status(hit_count + raw_count, warnings)
        steps.append(
            workflow_step_state(
                step_id="paper-memory",
                status=answer_status,
                label="Paper Memory",
                summary=f"命中 {hit_count} 篇论文记忆、{raw_count} 个原文片段。",
                warnings=warnings,
                updated_at=updated_at,
                artifacts=[artifact] if artifact else [],
            )
        )

    decision_output = outputs.get("research_decision")
    if isinstance(decision_output, dict):
        decision_status = str(
            decision_output.get("decision_status") or "partial"
        )
        warnings = [
            str(warning)
            for warning in decision_output.get("warnings", []) or []
        ]
        decision_artifacts = [
            item
            for item in decision_output.get("artifacts", []) or []
            if isinstance(item, dict)
        ]
        evidence_quality = (
            decision_output.get("evidence_quality")
            if isinstance(
                decision_output.get("evidence_quality"),
                dict,
            )
            else {}
        )
        steps.append(
            workflow_step_state(
                step_id="gap-board",
                status=(
                    decision_status
                    if decision_status
                    in {"complete", "partial", "blocked"}
                    else "partial"
                ),
                label="Gap Board",
                summary=(
                    f"{decision_status}: {gap_evidence_summary(evidence_quality)}"
                ),
                warnings=warnings,
                updated_at=updated_at,
                artifacts=decision_artifacts[:2],
            )
        )
        experiment_status = str(
            decision_output.get("experiment_status") or "blocked"
        )
        missing = decision_output.get("missing_execution_fields") or []
        steps.append(
            workflow_step_state(
                step_id="experiment-planner",
                status=experiment_step_status(experiment_status),
                label="Experiment Plan",
                summary=(
                    "缺少满足目标硬约束的全文实验锚点。"
                    if experiment_status == "blocked"
                    else (
                        "实验 anchor："
                        f"{decision_output.get('anchor_paper_title') or 'N/A'}。"
                    )
                ),
                warnings=(
                    warnings + (["项目缺项：" + "、".join(missing)] if missing else [])
                    if experiment_status in {"blocked", "partial"}
                    else []
                ),
                updated_at=updated_at,
                artifacts=decision_artifacts[2:],
            )
        )

    return steps


def serialize_artifact_refs(
    artifacts: list[dict],
) -> list[dict[str, str]]:
    return [
        artifact_ref(artifact)
        for artifact in artifacts
        if isinstance(artifact, dict)
    ]


def serialize_workflow_steps(
    steps: list[WorkflowStepState],
) -> list[dict]:
    return [step.model_dump() for step in steps]


def current_agent_tool(plan: dict) -> str:
    for step in plan.get("steps", []) or []:
        if isinstance(step, dict) and step.get("status") == "running":
            return str(
                step.get("tool") or step.get("title") or ""
            )
    for step in plan.get("steps", []) or []:
        if isinstance(step, dict) and step.get("status") == "queued":
            return str(
                step.get("tool") or step.get("title") or ""
            )
    return ""


def _guard_agent_write(connection: Any, run_id: str, execution: Any) -> None:
    """Fence the write in the transaction that commits tool effects or a terminal snapshot."""
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")
    row = fetch_agent_run_dict(connection, run_id)
    if row["status"] in TERMINAL_AGENT_RUN_STATUSES:
        raise LeaseLost(f"Agent run {run_id} is already terminal")
    if getattr(execution, "worker_id", None):
        job = connection.execute(
            """SELECT cancellation_requested FROM jobs WHERE id=? AND project_id=?
               AND status='running' AND lease_owner=? AND lease_until > ?""",
            (run_id, row["project_id"], execution.worker_id, utc_now()),
        ).fetchone()
        if job is None or execution.job_id != run_id:
            raise LeaseLost(f"Agent worker lost its lease for {run_id}")
        if job["cancellation_requested"] or row["cancellation_requested"]:
            raise JobCancelled(f"Agent run {run_id} cancelled")


def persist_agent_run_progress(
    connection: Any,
    run_id: str,
    plan: dict,
    status: str,
    *,
    outputs: dict[str, object] | None = None,
    papers: list[dict] | None = None,
    artifacts: list[dict] | None = None,
    result_artifact_id: str | None = None,
    warnings: list[str] | None = None,
    run_status_summary: str | None = None,
    execution: Any = None,
    commit: bool = True,
) -> None:
    if execution is not None:
        _guard_agent_write(connection, run_id, execution)
    papers = papers if papers is not None else plan.get("papers", [])
    artifacts = artifacts if artifacts is not None else plan.get("artifact_refs", [])
    # Cancellation/failure callbacks have no new observations. Keep the last
    # workflow snapshot, including the per-step artifact references.
    preserve_workflow = outputs is None and isinstance(plan.get("workflow_steps"), list)
    outputs = outputs if outputs is not None else _restored_tool_outputs(plan)
    updated_at = utc_now()
    run_summary = agent_run_summary(
        plan,
        outputs,
        len(papers),
        artifacts,
    )
    history = plan.setdefault("execution_warnings", [])
    for message in warnings or []:
        if message and message not in history:
            history.append(message)
    raw_warnings = [
        *history,
        *[str(item) for item in run_summary["warnings"]],
    ]
    merged_warnings = unique_strings(raw_warnings)
    active_tool = (
        ""
        if status in TERMINAL_AGENT_RUN_STATUSES
        else current_agent_tool(plan)
    )
    if run_status_summary is not None:
        summary_text = run_status_summary
    elif status == "running":
        summary_text = (
            f"running: {active_tool or 'deterministic workflow'}."
        )
    elif status == "failed":
        summary_text = (
            "failed: Bounded Research Agent stopped with an error."
        )
    elif status == "cancelled":
        summary_text = (
            "cancelled: Bounded Research Agent stopped by user request."
        )
    else:
        summary_text = str(run_summary["summary"])
    summary_metrics = collect_agent_summary_metrics(
        plan,
        len(papers),
    )
    summary_metrics.update(
        build_warning_summary_metrics(raw_warnings)
    )
    summary_metrics["evidence_status"] = _evidence_status(outputs)
    summary_metrics["experiment_status"] = (
        outputs["research_decision"].get("experiment_status") or "unknown"
        if "research_decision" in outputs else "not_run"
    )
    decision = outputs.get("research_decision") or {}
    for key in ("independent_work_count", "conflicted_gap_group_count", "missing_execution_fields"):
        if key in decision:
            summary_metrics[key] = decision[key]
    plan["status"] = status
    plan["result_artifact_id"] = result_artifact_id
    plan["summary_metrics"] = summary_metrics
    plan["warnings"] = merged_warnings
    plan["artifact_refs"] = serialize_artifact_refs(artifacts)
    if not preserve_workflow:
        plan["workflow_steps"] = serialize_workflow_steps(
            agent_workflow_steps(outputs, artifacts, updated_at)
        )
    plan["run_status_summary"] = summary_text
    plan["paper_count"] = len(papers)
    plan["current_tool"] = active_tool
    plan["queued_at"] = str(
        plan.get("queued_at")
        or plan.get("created_at")
        or updated_at
    )
    if status == "running" and not plan.get("started_at"):
        plan["started_at"] = updated_at
    if status in TERMINAL_AGENT_RUN_STATUSES:
        if status in {"failed", "cancelled"}:
            state = _bounded_state(plan)
            state["stop_reason"] = "用户取消" if status == "cancelled" else "执行失败"
            if state.get("search_history") and not state["search_history"][-1]["stop_reason"]:
                state["search_history"][-1]["stop_reason"] = state["stop_reason"]
        plan["completed_at"] = str(
            plan.get("completed_at") or updated_at
        )
    plan["last_heartbeat"] = updated_at
    plan["updated_at"] = updated_at
    plan["tool_outputs"] = output_summary(outputs)
    plan["papers"] = papers

    update_agent_run_progress(
        connection,
        run_id=run_id,
        status=status,
        plan=plan,
        result_artifact_id=result_artifact_id,
        updated_at=updated_at,
    )
    if commit:
        connection.commit()


def fetch_agent_run_dict(connection: Any, run_id: str) -> dict:
    run = fetch_agent_run(connection, run_id)
    if run is None:
        raise HTTPException(
            status_code=404,
            detail="Bounded Research Agent run not found",
        )
    return run


def parse_agent_plan(value: str) -> dict:
    try:
        parsed = json.loads(value or "{}")
    except json.JSONDecodeError:
        parsed = {}
    return parsed if isinstance(parsed, dict) else {}


def agent_status_response_from_run(
    connection: Any,
    run_dict: dict,
) -> AgentRunStatusResponse:
    plan = parse_agent_plan(run_dict.get("plan_json", "{}"))
    steps = (
        plan.get("steps")
        if isinstance(plan.get("steps"), list)
        else []
    )
    report_status, artifact_dict = resolve_report(connection, run_dict, plan)
    artifact = Artifact.model_validate(artifact_dict) if artifact_dict else None

    artifact_refs_payload = _intermediate_refs(connection, run_dict, plan)
    workflow_steps_payload = (
        plan.get("workflow_steps")
        if isinstance(plan.get("workflow_steps"), list)
        else []
    )
    # Resolve the saved snapshot first. Downgrade only the API projection,
    # never rewrite the historical plan, report, or its binding.
    metrics = plan.get("summary_metrics") if isinstance(plan.get("summary_metrics"), dict) else {}
    recorded = plan.get("tool_outputs")
    decision = recorded.get("research_decision") if isinstance(recorded, dict) else None
    restored = _restored_decision(decision) if isinstance(decision, dict) else {}
    if restored and restored != decision:
        for item in (metrics, metrics.get("research_decision_metrics"),
                     *(step.get("metrics") for step in steps
                       if isinstance(step, dict) and step.get("tool") == "research_decision")):
            if isinstance(item, dict):
                for key in ("experiment_status", "decision_status"):
                    if key in item and key in restored:
                        item[key] = restored[key]
        for step in workflow_steps_payload:
            if (isinstance(step, dict) and step.get("step_id") in {"gap-board", "experiment-planner"}
                    and step.get("status") in {"complete", "ready"}):
                step.update(status="partial", summary=restored["warnings"][-1])
    papers_payload = (
        plan.get("papers")
        if isinstance(plan.get("papers"), list)
        else []
    )
    return AgentRunStatusResponse(
        **searches.audit_projection(plan),
        run_id=str(run_dict["id"]),
        project_id=run_dict["project_id"],
        plan_artifact_id=run_dict.get("plan_artifact_id"),
        report_status=report_status,
        result_artifact_id=artifact.id if artifact else None,
        agent_label=BOUNDED_AGENT_LABEL,
        execution_mode=str(
            plan.get("execution_mode") or "deterministic_tool_graph"
        ),  # type: ignore[arg-type]
        model_call=(
            plan.get("model_call")
            if isinstance(plan.get("model_call"), dict)
            else None
        ),
        status=str(run_dict["status"]),  # type: ignore[arg-type]
        steps=[
            step
            for step in steps
            if isinstance(step, dict)
        ],
        summary_metrics=metrics,
        warnings=[
            str(warning)
            for warning in plan.get("warnings", []) or []
        ],
        artifact_refs=[
            ArtifactRef.model_validate(ref)
            for ref in artifact_refs_payload
            if isinstance(ref, dict)
        ],
        workflow_steps=[
            WorkflowStepState.model_validate(step)
            for step in workflow_steps_payload
            if isinstance(step, dict)
        ],
        run_status_summary=str(
            plan.get("run_status_summary") or ""
        ),
        current_tool="" if run_dict["status"] in TERMINAL_AGENT_RUN_STATUSES else str(
            plan.get("current_tool") or current_agent_tool(plan)
        ),
        papers=[
            paper
            for paper in papers_payload
            if isinstance(paper, dict)
        ],
        paper_count=int(
            plan["paper_count"] if "paper_count" in plan else infer_agent_paper_count(
                plan,
                (
                    plan.get("papers", [])
                    if isinstance(plan.get("papers"), list)
                    else []
                ),
            )
        ),
        artifact=artifact,
        queued_at=str(
            plan.get("queued_at")
            or run_dict.get("created_at")
            or ""
        ),
        started_at=str(plan.get("started_at") or ""),
        completed_at=(
            str(plan.get("completed_at") or "") or None
        ),
        last_heartbeat=str(
            plan.get("last_heartbeat")
            or run_dict.get("updated_at")
            or ""
        ),
        updated_at=str(run_dict.get("updated_at") or ""),
    )


def execute_response_from_status(
    status: AgentRunStatusResponse,
) -> AgentExecuteResponse:
    return AgentExecuteResponse(
        action_mode=status.action_mode,
        search_history=status.search_history,
        plan_revisions=status.plan_revisions,
        stop_reason=status.stop_reason,
        run_id=status.run_id,
        project_id=status.project_id,
        plan_artifact_id=status.plan_artifact_id,
        result_artifact_id=status.result_artifact_id,
        report_status=status.report_status,
        agent_label=status.agent_label,
        execution_mode=status.execution_mode,
        model_call=status.model_call,
        status=status.status,
        artifact=status.artifact,
        papers=status.papers,
        paper_count=status.paper_count,
        summary_metrics=status.summary_metrics,
        run_status_summary=status.run_status_summary,
        warnings=status.warnings,
        artifact_refs=status.artifact_refs,
        workflow_steps=status.workflow_steps,
        steps=status.steps,
        queued_at=status.queued_at,
        started_at=status.started_at,
        completed_at=status.completed_at,
        current_tool=status.current_tool,
        last_heartbeat=status.last_heartbeat,
        updated_at=status.updated_at,
    )


def mark_queued_agent_steps_cancelled(plan: dict) -> None:
    for step in plan.get("steps", []) or []:
        if (
            isinstance(step, dict)
            and step.get("status") in {"queued", "running"}
        ):
            step["status"] = "cancelled"


def _active_run_for_callback(connection: Any, run_id: str) -> dict | None:
    """A delayed worker callback cannot replace an already committed outcome."""
    connection.execute("BEGIN IMMEDIATE")
    run = fetch_agent_run_dict(connection, run_id)
    return None if run["status"] in TERMINAL_AGENT_RUN_STATUSES else run


def run_agent_loop_background(run_id: str) -> None:
    try:
        run_agent_loop(run_id)
    except Exception as error:  # noqa: BLE001
        try:
            with get_connection() as connection:
                run_dict = _active_run_for_callback(connection, run_id)
                if run_dict is None:
                    return
                plan = parse_agent_plan(run_dict["plan_json"])
                for step in plan.get("steps", []) or []:
                    if (
                        isinstance(step, dict)
                        and step.get("status") == "running"
                    ):
                        step["status"] = "failed"
                        break
                persist_agent_run_progress(
                    connection,
                    run_id,
                    plan,
                    "failed",
                    warnings=[
                        f"Bounded Research Agent run failed: {error}"
                    ],
                    run_status_summary=f"failed: {error}",
                    commit=False,
                )
                insert_tool_event(
                    connection,
                    run_dict["session_id"],
                    "agent.execute",
                    "failed",
                    str(error)[:500],
                    utc_now(),
                )
                connection.commit()
        except Exception:
            return


def _bounded_state(plan: dict[str, Any]) -> dict[str, Any]:
    state = plan.get("bounded_agent")
    if not isinstance(state, dict):
        state = {}
        plan["bounded_agent"] = state
    state.setdefault("version", "bounded-research-agent.v2")
    state.setdefault("budgets", AgentBudgets().to_dict())
    state.setdefault("steps_executed", 0)
    state.setdefault("replans", 0)
    # `replans` is a deprecated compatibility alias. Every accepted or rejected
    # versioned revision attempt increments both counters.
    state.setdefault("plan_revision_count", int(state.get("replans") or 0))
    state.setdefault("active_revision_id", "")
    state.setdefault("revision_fingerprints", [])
    state.setdefault("revision_history", [])
    state.setdefault("retired_steps", [])
    state.setdefault("model_calls", 0)
    state.setdefault("estimated_cost_usd", 0.0)
    state.setdefault("runtime_seconds_used", 0.0)
    state.setdefault("consecutive_failures", 0)
    state.setdefault("trace", [])
    state.setdefault("last_observation", {"type": "run_started"})
    state.setdefault("fallback_reason", "")
    state.setdefault("needs_replan", False)
    return state


def _agent_budgets(state: dict[str, Any]) -> AgentBudgets:
    payload = state.get("budgets") if isinstance(state.get("budgets"), dict) else {}
    max_cost = payload.get("max_cost_usd")
    return AgentBudgets(
        max_steps=max(1, int(payload.get("max_steps") or 8)),
        max_replans=max(0, int(payload.get("max_replans") or 0)),
        max_runtime_seconds=max(1, int(payload.get("max_runtime_seconds") or 900)),
        max_model_calls=max(1, int(payload.get("max_model_calls") or 8)),
        max_cost_usd=(
            float(max_cost)
            if isinstance(max_cost, (int, float)) and float(max_cost) > 0
            else None
        ),
    )


def restore_bounded_checkpoint(
    plan: dict[str, Any],
    durable_checkpoint: dict[str, Any] | None,
) -> None:
    if not isinstance(durable_checkpoint, dict):
        return
    checkpoint_plan = (
        durable_checkpoint.get("plan")
        if isinstance(durable_checkpoint.get("plan"), dict)
        else {}
    )
    checkpoint_state = (
        durable_checkpoint.get("bounded_agent")
        if isinstance(durable_checkpoint.get("bounded_agent"), dict)
        else checkpoint_plan.get("bounded_agent")
        if isinstance(checkpoint_plan.get("bounded_agent"), dict)
        else None
    )
    if checkpoint_state is None:
        return
    if any(not plan.get(key) or checkpoint_plan.get(key) != plan[key]
           for key in ("run_id", "project_id")):
        return
    current = _bounded_state(plan)
    checkpoint_progress = (
        int(checkpoint_state.get("steps_executed") or 0),
        int(
            checkpoint_state.get("plan_revision_count")
            or checkpoint_state.get("replans")
            or 0
        ),
        len(checkpoint_state.get("trace") or []),
    )
    current_progress = (
        int(current.get("steps_executed") or 0),
        int(current.get("plan_revision_count") or current.get("replans") or 0),
        len(current.get("trace") or []),
    )
    if checkpoint_progress <= current_progress:
        return
    # A later checkpoint may add observations, never erase committed ones
    # or grant new limits.
    for key in ("search_history", "trace", "revision_history"):
        prefix = current.get(key) or []
        snapshot = checkpoint_state.get(key) or []
        if len(snapshot) < len(prefix):
            return
        if key == "search_history" and any(a.get("step_id") != b.get("step_id")
                                           for a, b in zip(prefix, snapshot)):
            return
    checkpoint_state = dict(checkpoint_state)
    checkpoint_state["budgets"] = current["budgets"]
    for key in ("model_calls", "runtime_seconds_used", "estimated_cost_usd", "replans", "plan_revision_count"):
        checkpoint_state[key] = max(current.get(key) or 0, checkpoint_state.get(key) or 0)
    # Checkpoints contain already-sanitized observations. Applying the LLM
    # prompt depth/length limits here would truncate the recoverable trace.
    plan["bounded_agent"] = checkpoint_state
    for key in (
        "steps",
        "tool_outputs",
        "papers",
        "artifact_refs",
        "report_status",
        "execution_mode",
        "summary_metrics",
        "workflow_steps",
        "warnings",
        "current_tool",
    ):
        if key in checkpoint_plan:
            plan[key] = checkpoint_plan[key]


def _restored_decision(value: dict) -> dict:
    """Do not reinterpret an old paper configuration as verified project access."""
    decision = dict(value)
    missing = decision.get("missing_execution_fields")
    works = decision.get("independent_work_count")
    if decision.get("experiment_status") == "ready" and missing != []:
        decision["experiment_status"] = "partial"
    if decision.get("decision_status") == "complete" and (
        type(works) is not int or works < 2 or decision.get("experiment_status") != "ready"
        or decision.get("conflicted_gap_group_count") != 0
    ):
        decision["decision_status"] = "partial"
    if value != decision:
        decision["warnings"] = [
            *(value.get("warnings") or []),
            "历史决策缺少独立作品或执行条件核验，请重新生成。",
        ]
    return decision


def _restored_tool_outputs(plan: dict[str, Any]) -> dict[str, Any]:
    """Restore actual observations only; older snapshots fabricated empty tools."""
    recorded = plan.get("tool_outputs")
    if not isinstance(recorded, dict):
        return {}
    restored = {}
    for step in plan.get("steps") or []:
        if not isinstance(step, dict):
            continue
        tool = step.get("tool")
        value = recorded.get(tool)
        if not isinstance(value, dict) or not value:
            continue
        outcome = (step.get("metrics") or {}).get("tool_result_status")
        if step.get("status") in {"done", "partial", "blocked", "failed"} or outcome == "retryable_error":
            if outcome or (not plan.get("report_status") and step.get("status") == "done"):
                restored[tool] = _restored_decision(value) if tool == "research_decision" else dict(value)
    return restored


def _intermediate_refs(connection: Any, run: dict, plan: dict) -> list[dict]:
    """Refs must be backed by an actual non-report observation from this run."""
    ids = set()
    for tool, data in _restored_tool_outputs(plan).items():
        if tool not in {"save_artifact", "update_timeline", "create_plan"}:
            ids.add(data.get("artifact_id"))
            ids.update(data.get("artifact_ids") or [])
    ids.difference_update({None, "", run.get("plan_artifact_id"), run.get("result_artifact_id"), saved_report_id(plan)})
    ordered = list(dict.fromkeys(
        item["id"] for item in plan.get("artifact_refs") or []
        if isinstance(item, dict) and item.get("id") in ids
    ))
    if not ordered:
        return []
    rows = connection.execute(
        """SELECT id, title, kind, created_at FROM artifacts
           WHERE project_id=? AND id IN (SELECT value FROM json_each(?))
             AND (idempotency_key IS NULL OR idempotency_key=? || kind || ':' || title)""",
        (run["project_id"], json.dumps(ordered), f"job:{run['id']}:"),
    )
    by_id = {row["id"]: dict(row) for row in rows}
    return [by_id[key] for key in ordered if key in by_id]


def _build_agent_context(
    connection: Any,
    run_dict: dict[str, Any],
    project: dict[str, Any],
    plan: dict[str, Any],
) -> ToolContext:
    outputs = _restored_tool_outputs(plan)
    artifacts = {}
    for ref in _intermediate_refs(connection, run_dict, plan):
        artifacts[ref["id"]] = ref
    saved_id = saved_report_id(plan)
    if not report_row(connection, run_dict, saved_id, "report_draft"):
        saved_id = None
    # Restore only references produced by each observation, never the last file.
    for name, data in outputs.items():
        if name in {"save_artifact", "update_timeline"}:
            continue
        if data.get("artifact_id") in artifacts:
            data["artifact"] = artifacts[data["artifact_id"]]
        if "artifact_ids" in data:
            data["artifacts"] = [artifacts[i] for i in data["artifact_ids"] if i in artifacts]
    return ToolContext(
        run_id=str(run_dict["id"]), project=project, task=str(run_dict["task"]), plan=plan,
        papers=[p for p in plan.get("papers", []) if isinstance(p, dict)],
        artifacts=list(artifacts.values()), outputs=outputs, artifact_id=saved_id,
        summary_metrics={s["tool"]: s["metrics"] for s in plan["steps"] if s.get("metrics")},
    )


def _step_for_tool(plan: dict[str, Any], tool_name: str) -> dict[str, Any] | None:
    return next(
        (
            step for step in plan.get("steps", []) or []
            if isinstance(step, dict) and str(step.get("tool") or "") == tool_name
            and step.get("status") in {"queued", "running"}
        ),
        None,
    )


def _eligible_agent_tools(
    plan: dict[str, Any],
    context: ToolContext,
    registry: Any,
) -> list[str]:
    outputs = context.outputs
    has_papers = bool(context.papers)
    has_research_output = any(
        tool in outputs
        for tool in (
            "literature_search",
            "direction_review",
            "research_memory_query",
            "research_decision",
        )
    )
    eligible: list[str] = []
    for step in plan.get("steps", []) or []:
        if not isinstance(step, dict) or step.get("status") != "queued":
            continue
        tool = str(step.get("tool") or "")
        if tool == "create_plan" or not registry.has(tool):
            continue
        if context.artifact_id and tool != "update_timeline":
            continue
        if tool == "literature_search":
            eligible.append(tool)
        elif tool == "direction_review" and (
            has_papers or "literature_search" in outputs
        ):
            eligible.append(tool)
        elif tool == "research_memory_query" and (
            has_papers
            or "literature_search" in outputs
            or "direction_review" in outputs
        ):
            eligible.append(tool)
        elif tool == "research_decision" and (
            "direction_review" in outputs
            or "research_memory_query" in outputs
        ):
            eligible.append(tool)
        elif tool == "save_artifact" and has_research_output:
            eligible.append(tool)
        elif tool == "update_timeline" and context.artifact_id:
            eligible.append(tool)
    state = plan.get("bounded_agent") or {}
    if (registry.has(searches.SEARCH) and searches.SEARCH not in eligible
            and searches.next_search(context, state)[0]):
        eligible.append(searches.SEARCH)
    return eligible


def _remaining_budgets(
    state: dict[str, Any],
    budgets: AgentBudgets,
    elapsed_seconds: float,
) -> dict[str, Any]:
    cost = float(state.get("estimated_cost_usd") or 0.0)
    return {
        "steps": max(0, budgets.max_steps - int(state.get("steps_executed") or 0)),
        "replans": max(0, budgets.max_replans - int(state.get("replans") or 0)),
        "runtime_seconds": max(0.0, budgets.max_runtime_seconds - elapsed_seconds),
        "model_calls": max(0, budgets.max_model_calls - int(state.get("model_calls") or 0)),
        "cost_usd": (
            max(0.0, budgets.max_cost_usd - cost)
            if budgets.max_cost_usd is not None
            else None
        ),
    }


def _agent_observation(
    state: dict[str, Any],
    context: ToolContext,
) -> dict[str, Any]:
    result = searches.observation(state, context)
    result["remaining_budgets"] = _remaining_budgets(
        state, _agent_budgets(state), float(state.get("runtime_seconds_used") or 0),
    )
    return result


def _validate_runtime_decision(
    decision: AgentActionDecision,
    eligible_tools: set[str],
) -> None:
    validate_tool_arguments(decision.tool if decision.action == "tool" else "", decision.arguments)
    if decision.action != "tool" and (decision.tool or decision.replan):
        raise ValueError("agent_action_non_tool_must_not_select_tool")
    if not isinstance(decision.replan, bool):
        raise ValueError("agent_action_replan_invalid")
    if decision.action == "fallback" and decision.audit and decision.audit.response_status == "invalid_response":
        raise ValueError("invalid_provider_action")
    if decision.action == "tool" and decision.tool not in eligible_tools:
        raise ValueError(
            f"agent_action_tool_not_allowed: {decision.tool or '<empty>'}"
        )
    if decision.action not in {"tool", "finish", "fallback"}:
        raise ValueError("agent_action_invalid")


def _append_agent_trace(
    state: dict[str, Any],
    *,
    observation: dict[str, Any],
    decision: AgentActionDecision | None,
    result: dict[str, Any],
    step_id: str = "",
) -> None:
    trace = state.get("trace")
    if not isinstance(trace, list):
        trace = []
        state["trace"] = trace
    trace.append(
        {
            "index": len(trace) + 1,
            "step_id": step_id,
            "recorded_at": utc_now(),
            "observation": sanitize_agent_payload(observation),
            "reasoning_summary": (
                decision.reasoning_summary[:1000] if decision is not None else ""
            ),
            "selected_tool": decision.tool if decision is not None else "",
            "arguments": sanitize_agent_payload(
                decision.arguments if decision is not None else {}
            ),
            "action": decision.action if decision is not None else "rejected",
            "result": sanitize_agent_payload(result),
            "checkpoint": {
                "steps_executed": int(state.get("steps_executed") or 0),
                "replans": int(state.get("replans") or 0),
                "model_calls": int(state.get("model_calls") or 0),
            },
        }
    )
    if len(trace) > 100:
        del trace[:-100]


def _execute_tool(connection: Any, registry: Any, tool: str, context: ToolContext, run: dict) -> ToolResult:
    """Tool writes are committed together with their successful observation."""
    try:
        result = qualify_tool_result(registry.run(tool, context))
        if tool == "save_artifact" and result.status == "success":
            artifact_id = result.data.get("artifact_id")
            if not report_row(connection, run, artifact_id, "report_draft"):
                raise ValueError("save_artifact did not produce an owned report draft")
        if result.status in {"retryable_error", "fatal_error"} or (
            tool == "save_artifact" and result.status != "success"
        ):
            connection.rollback()
        return result
    except (LeaseLost, JobCancelled):
        raise
    except Exception as error:
        connection.rollback()
        fatal = isinstance(error, (ValueError, KeyError, PermissionError, HTTPException))
        message = str(error) or error.__class__.__name__
        return ToolResult(tool, "fatal_error" if fatal else "retryable_error", message, data={"errors": [message]})


def _apply_tool_result(
    context: ToolContext,
    plan: dict[str, Any],
    result: ToolResult,
) -> dict[str, Any]:
    context.outputs[result.tool] = {**result.data, "tool_result_status": result.status}
    metrics = result.summary_metrics or infer_tool_summary_metrics(result.data)
    metrics = {**metrics, "tool_result_status": result.status}
    context.summary_metrics[result.tool] = metrics
    papers = result.data.get("papers")
    if isinstance(papers, list) and papers:
        context.papers = [item for item in papers if isinstance(item, dict)]
        plan["papers"] = context.papers
    if result.tool == "save_artifact" and result.status == "success":
        context.artifact_id = result.data.get("artifact_id")
        metrics["artifact_id"] = context.artifact_id
        plan["report_status"] = "draft"
    elif result.tool not in {"save_artifact", "update_timeline"}:
        artifact = result.data.get("artifact")
        if isinstance(artifact, dict):
            context.artifacts.append(artifact)
        artifacts = result.data.get("artifacts")
        if isinstance(artifacts, list):
            context.artifacts.extend(item for item in artifacts if isinstance(item, dict))
    step_status = {
        "success": "done",
        "partial": "partial",
        "blocked": "blocked",
        "retryable_error": "queued",
        "fatal_error": "failed",
    }[str(result.status)]
    # A deterministic retrieval can finish with a short candidate list.
    # Keep its execution marker distinct from the partial business result.
    if (result.tool == "literature_search" and result.status == "partial"
            and plan.get("execution_mode") == "deterministic_tool_graph"):
        step_status = "done"
    step = _step_for_tool(plan, result.tool)
    if step is not None:
        mark_plan_step_by_id(plan, str(step.get("id") or ""), step_status, metrics)
    return metrics


def _bounded_checkpoint(
    execution: Any,
    plan: dict[str, Any],
    state: dict[str, Any],
    tool_name: str,
    progress: int,
) -> None:
    if execution is None:
        return
    execution.checkpoint(
        tool_name,
        progress,
        {
            "execution_mode": plan.get("execution_mode"),
            "bounded_agent": state,
            "plan": plan,
        },
    )


def _attempt_plan_revision(
    *,
    connection: Any,
    execution: Any,
    run_dict: dict[str, Any],
    plan: dict[str, Any],
    state: dict[str, Any],
    context: ToolContext,
    registry: Any,
    provider: Any,
    budgets: AgentBudgets,
    observation: dict[str, Any],
    elapsed: float,
    trigger: str,
    preferred_tool: str = "",
    attempt: dict | None = None,
) -> Any:
    previous = remaining_plan_steps(plan)
    source_observation = state.get("last_observation")
    source_tool = (
        str(source_observation.get("tool") or "")
        if isinstance(source_observation, dict)
        else ""
    )
    source_tool_result_id = str(state.get("last_tool_result_id") or "") or None
    fallback_reason = ""
    candidate: PlanRevisionCandidate | None = None
    proposal = getattr(provider, "propose_plan_revision", None)
    can_call_model = (
        callable(proposal)
        and int(state.get("model_calls") or 0) < budgets.max_model_calls
    )
    if trigger in {"evidence_gap", "local_retry"} and attempt:
        # Only the server can mint and prioritize an additional attempt.
        candidate = PlanRevisionCandidate(
            reason=attempt["detail"],
            revised_remaining_step_ids=[attempt["id"], *(
                s["id"] for s in previous if s["id"] != attempt["id"]
            )],
            retry_step_ids=[attempt["id"]],
        )
    elif can_call_model:
        state["model_calls"] = int(state.get("model_calls") or 0) + 1
        try:
            candidate = proposal(
                observation,
                [{key: s[key] for key in ("id", "tool", "status", "attempt_of", "kind") if key in s}
                 for s in previous],
                registry.describe(),
                _remaining_budgets(state, budgets, elapsed),
            )
            if not isinstance(candidate, PlanRevisionCandidate):
                raise ValueError("plan_revision_candidate_invalid")
        except Exception:
            fallback_reason = "invalid_plan_revision_candidate"
    else:
        fallback_reason = (
            "max_model_calls_budget_reached"
            if callable(proposal)
            else "provider_has_no_plan_revision"
        )

    model_request_id: str | None = None
    if candidate is not None and candidate.audit is not None:
        model_request_id = insert_model_call_audit(
            connection,
            project_id=str(run_dict["project_id"]),
            run_id=str(run_dict["id"]),
            audit=candidate.audit.to_dict(),
        )
        state["estimated_cost_usd"] = round(
            float(state.get("estimated_cost_usd") or 0.0)
            + float(candidate.audit.estimated_cost_usd or 0.0),
            8,
        )
        fallback_reason = candidate.deterministic_fallback_reason or fallback_reason

    if candidate is None or candidate.deterministic_fallback_reason:
        fallback_reason = fallback_reason or "deterministic_revision_policy"
        candidate = deterministic_revision_candidate(
            previous,
            reason=(
                f"Revise remaining steps after {trigger}; deterministic policy "
                "preserves completed history and research-state gates."
            ),
            preferred_tool=preferred_tool,
            source_tool=source_tool,
            fallback_reason=fallback_reason,
        )

    previous_fingerprints = {
        str(value)
        for value in state.get("revision_fingerprints", [])
        if isinstance(value, str)
    }
    revision = build_plan_revision(
        run_id=str(run_dict["id"]),
        plan=plan,
        candidate=candidate,
        trigger=trigger,
        source_tool_result_id=source_tool_result_id,
        model_request_id=model_request_id,
        registered_tools=registry.names(),
        budgets=budgets,
        revision_attempts=int(
            state.get("plan_revision_count") or state.get("replans") or 0
        ),
        previous_fingerprints=previous_fingerprints,
    )
    stored_revision = insert_plan_revision(connection, revision)
    history = state.get("revision_history")
    if not isinstance(history, list):
        history = []
        state["revision_history"] = history
    already_recorded = any(
        isinstance(item, dict)
        and str(item.get("revision_id") or "") == stored_revision.revision_id
        for item in history
    )
    if not already_recorded:
        count = int(state.get("plan_revision_count") or state.get("replans") or 0) + 1
        state["plan_revision_count"] = count
        state["replans"] = count
        history.append(
            {
                "revision_id": stored_revision.revision_id,
                "parent_revision_id": stored_revision.parent_revision_id,
                "trigger": stored_revision.trigger,
                "reason": stored_revision.reason,
                "created_at": stored_revision.created_at,
                "validation_result": stored_revision.validation_result,
                "plan_diff": stored_revision.plan_diff,
            }
        )
    apply_accepted_plan_revision(plan, stored_revision)
    if trigger == "model_requested_revision" and preferred_tool in _eligible_agent_tools(plan, context, registry):
        # The provider already chose and paid for this action. Couple the
        # remaining authorized step and its scoped arguments to this commit.
        selected = _step_for_tool(plan, preferred_tool)
        if selected is not None:
            state["pending_step_id"] = selected["id"]
            if context.arguments:
                selected["arguments"] = dict(context.arguments)
    accepted = stored_revision.validation_result.get("status") == "accepted"
    if not already_recorded:
        history[-1]["applied"] = accepted and (
            [s["id"] for s in remaining_plan_steps(plan)] == stored_revision.plan_diff["revised_order"]
        )
    if attempt is not None:
        if accepted and attempt["id"] in stored_revision.plan_diff["revised_order"]:
            attempt["revision_id"] = stored_revision.revision_id
            if trigger == "evidence_gap":
                state["pending_step_id"] = attempt["id"]
        else:
            # A rejected revision never grants another invocation.
            attempt["status"] = "blocked"
    state["needs_replan"] = False
    state["needs_plan_revision"] = False
    validation_status = str(
        stored_revision.validation_result.get("status") or "rejected"
    )
    insert_tool_event(
        connection,
        str(run_dict["session_id"]),
        "agent.plan_revision",
        "done" if validation_status == "accepted" else "partial",
        (
            f"PlanRevision {stored_revision.revision_id} {validation_status}: "
            f"{stored_revision.reason}"
        )[:500],
        utc_now(),
    )
    persist_agent_run_progress(
        connection,
        str(run_dict["id"]),
        plan,
        "running",
        execution=execution,
        outputs=context.outputs,
        papers=context.papers,
        artifacts=context.artifacts,
        warnings=(
            []
            if validation_status == "accepted"
            else [
                "Plan revision rejected: "
                + ", ".join(stored_revision.validation_result.get("reasons") or [])
            ]
        ),
        run_status_summary=(
            f"running: plan revision {validation_status}."
        ),
    )
    _bounded_checkpoint(
        execution,
        plan,
        state,
        "plan_revision",
        min(90, 10 + int(state.get("steps_executed") or 0) * 10),
    )
    return stored_revision


def _evidence_status(outputs: dict) -> str:
    unavailable = next((
        trace["status"] for tool in ("direction_review", "literature_search")
        if (trace := (outputs.get(tool) or {}).get("search_trace"))
        and trace.get("status") in {"failed", "blocked"}
    ), None)
    memory = outputs.get("research_memory_query")
    if isinstance(memory, dict):
        status = memory.get("reliability_status")
        if (status in {"no_reliable_hit", "no_memory"} or memory.get("answer_status") == "blocked"
                or memory.get("tool_result_status") in {"blocked", "retryable_error", "fatal_error"}):
            return unavailable or "no_reliable_hit"
        if (memory.get("hit_count") or memory.get("memory_hit_count") or memory.get("raw_chunk_count")):
            return "partial" if memory.get("answer_status") == "partial" else str(status or "unknown")
        return unavailable or "no_reliable_hit"
    direction = outputs.get("direction_review")
    if isinstance(direction, dict) and int(direction.get("relevant_read_count") or 0) > 0:
        return "relevant_readings" if direction.get("review_status") == "complete" else "partial"
    if unavailable:
        return unavailable
    if direction or "literature_search" in outputs:
        return "no_reliable_hit"
    return "not_run"


def _mark_remaining_steps(plan: dict[str, Any], status: str) -> None:
    for step in plan.get("steps", []) or []:
        if isinstance(step, dict) and step.get("status") in {"queued", "running"}:
            step["status"] = status


def _terminal_outcome(connection: Any, run: dict) -> dict[str, Any]:
    outcome = {"run_id": run["id"], "status": run["status"]}
    plan = parse_agent_plan(run["plan_json"])
    _, report = resolve_report(connection, run, plan)
    if report:
        outcome["artifact_id"] = report["id"]
    reason = (plan.get("bounded_agent") or {}).get("stop_reason")
    if reason:
        outcome["reason"] = reason
    return outcome


def _stop_bounded_agent(
    connection: Any, run_dict: dict, plan: dict, context: ToolContext, state: dict,
    *, reason: str, execution: Any,
) -> dict[str, Any]:
    _mark_remaining_steps(plan, "blocked")
    state["stop_reason"] = reason
    if state.get("search_history") and not state["search_history"][-1]["stop_reason"]:
        state["search_history"][-1]["stop_reason"] = reason
    # Keep last_observation intact: a safe stop is not a tool result.
    summary = f"partial: {reason}"
    if _evidence_status(context.outputs) == "no_reliable_hit":
        summary += " (no_reliable_hit)"
    insert_tool_event(connection, run_dict["session_id"], "bounded_agent.stop", "blocked", summary[:500], utc_now())
    persist_agent_run_progress(
        connection, run_dict["id"], plan, "partial", execution=execution,
        outputs=context.outputs, papers=context.papers, artifacts=context.artifacts,
        warnings=[reason], run_status_summary=summary,
    )
    return {"run_id": run_dict["id"], "status": "partial", "reason": reason}


def _finalize_bounded_agent(
    connection: Any, run_dict: dict, project: dict, plan: dict, context: ToolContext,
    *, execution: Any,
) -> dict[str, Any]:
    """One terminal transaction for bounded, local and fallback execution."""
    run_id = run_dict["id"]
    _guard_agent_write(connection, run_id, execution)
    if agent_cancellation_requested(connection, run_id):
        mark_queued_agent_steps_cancelled(plan)
        persist_agent_run_progress(connection, run_id, plan, "cancelled")
        return {"run_id": run_id, "status": "cancelled"}
    draft_id = saved_report_id(plan)
    draft = report_row(connection, run_dict, draft_id, "report_draft")
    if not draft or draft_id != context.artifact_id:
        return _stop_bounded_agent(
            connection, run_dict, plan, context, _bounded_state(plan), execution=execution,
            reason="missing or unverified save_artifact report draft",
        )
    _mark_remaining_steps(plan, "blocked")
    summary = agent_run_summary(plan, context.outputs, len(context.papers), context.artifacts)
    evidence = _evidence_status(context.outputs)
    incomplete = any(
        step.get("status") != "done"
        or (step.get("metrics") or {}).get("tool_result_status") not in (None, "success")
        for step in plan["steps"]
    )
    final_status = str(summary["status"])
    state = _bounded_state(plan)
    if (incomplete or evidence not in {"reliable", "relevant_readings"}
            or unresolved_measurements(state)):
        final_status = "partial"
    elif final_status == "completed" and plan.get("execution_warnings"):
        final_status = "completed_with_warnings"
    summary_text = f"{final_status}: evidence={evidence}; intermediate artifacts={len(context.artifacts)}."
    plan["report_status"] = "final"
    state["stop_reason"] = ("已写入时间线并生成报告" if "update_timeline" in context.outputs
                            else "已保存报告，未执行剩余步骤")
    persist_agent_run_progress(
        connection, run_id, plan, final_status, commit=False,
        outputs=context.outputs, papers=context.papers, artifacts=context.artifacts,
        result_artifact_id=draft_id, run_status_summary=summary_text,
    )
    publish_report(connection, draft, context, final_status)
    insert_tool_event(
        connection, run_dict["session_id"],
        "bounded_agent.complete" if plan["execution_mode"] == "bounded_observe_reason_act" else "agent.execute",
        "done" if final_status == "completed" else "partial", summary_text, plan["updated_at"],
    )
    update_project_stage(connection, project_id=project["id"], stage="workflow-run", updated_at=plan["updated_at"])
    connection.commit()
    return {"run_id": run_id, "status": final_status, "artifact_id": draft_id}


def _run_tool_step(
    connection: Any, run_dict: dict, context: ToolContext, registry: Any,
    execution: Any, decision: AgentActionDecision, observation: dict, started: float, prior_runtime_seconds: float,
) -> ToolResult:
    """Both control loops share attempt, checkpoint, observation and commit semantics."""
    run_id = run_dict["id"]
    plan = context.plan
    state = _bounded_state(plan)
    tool_name = decision.tool
    step = _step_for_tool(plan, tool_name)
    if step is None:
        raise RuntimeError(f"Missing plan step for allowlisted tool {tool_name}")
    context.step_id = step["id"]
    if plan["execution_mode"] == "bounded_observe_reason_act":
        state["pending_step_id"] = step["id"]
    context.missing_targets = step.get("missing_targets")
    context.arguments = dict(step.get("arguments") or decision.arguments)
    if context.arguments:
        step["arguments"] = context.arguments
    if tool_name != searches.SEARCH and state.get("search_history"):
        last_search = state["search_history"][-1]
        if not last_search["stop_reason"]:
            last_search["stop_reason"] = "未选择补检，保留缺项"
    history = state["revision_history"]
    if history and history[-1].get("applied") and not history[-1].get("first_attempted_step_id"):
        entry = history[-1]
        entry["first_attempted_step_id"] = step["id"]
    previous = context.outputs.get(tool_name, {})
    prior_papers = context.papers
    mark_plan_step_by_id(plan, str(step.get("id") or ""), "running")
    insert_tool_event(
        connection,
        str(run_dict["session_id"]),
        tool_name,
        "running",
        f"Bounded Research Agent selected {tool_name}.",
        utc_now(),
    )
    persist_agent_run_progress(
        connection,
        run_id,
        plan,
        "running", execution=execution,
        outputs=context.outputs,
        papers=context.papers,
        artifacts=context.artifacts,
    )
    _bounded_checkpoint(
        execution,
        plan,
        state,
        tool_name,
        min(90, 10 + int(state.get("steps_executed") or 0) * 10),
    )
    if execution is not None:
        execution.raise_if_cancelled()
    if agent_cancellation_requested(connection, run_id):
        raise JobCancelled(f"Agent run {run_id} cancelled")
    result = _execute_tool(connection, registry, tool_name, context, run_dict)
    state["runtime_seconds_used"] = round(prior_runtime_seconds + time.monotonic() - started, 3)
    state["steps_executed"] = int(state.get("steps_executed") or 0) + 1
    _apply_tool_result(context, plan, result)
    result_observation = result.to_observation()
    state["last_observation"] = result_observation
    state.pop("pending_step_id", None)
    if history and history[-1].get("first_attempted_step_id") == step["id"]:
        entry = history[-1]
        if (entry["plan_diff"].get("revised_order") or [None])[0] == step["id"]:
            entry["executed_step_id"] = step["id"]
    if tool_name == searches.SEARCH:
        searches.record_search(context, state, step, result, previous, prior_papers)
    if result.status == "retryable_error":
        step["status"] = "failed"
        state["retry_parent"] = step["id"]
    if result.status in {"retryable_error", "fatal_error"}:
        state["consecutive_failures"] = int(
            state.get("consecutive_failures") or 0
        ) + 1
        state["needs_plan_revision"] = result.status == "retryable_error"
        state["needs_replan"] = state["needs_plan_revision"]
    else:
        state["consecutive_failures"] = 0
        state["needs_replan"] = False
        state["needs_plan_revision"] = False
    _append_agent_trace(
        state,
        observation=observation,
        decision=decision,
        result=result_observation,
        step_id=step["id"],
    )
    event_status = {
        "success": "done",
        "partial": "partial",
        "blocked": "blocked",
        "retryable_error": "partial",
        "fatal_error": "failed",
    }[str(result.status)]
    tool_result_event_id = insert_tool_event(
        connection,
        str(run_dict["session_id"]),
        tool_name,
        event_status,  # type: ignore[arg-type]
        result.summary[:500],
        utc_now(),
    )
    state["last_tool_result_id"] = tool_result_event_id
    persist_agent_run_progress(
        connection,
        run_id,
        plan,
        "running", execution=execution,
        outputs=context.outputs,
        papers=context.papers,
        artifacts=context.artifacts,
        warnings=(
            [f"{tool_name}: {result.status}: {result.summary}"]
            if result.status != "success"
            else []
        ),
    )
    _bounded_checkpoint(
        execution,
        plan,
        state,
        tool_name,
        min(95, 15 + int(state.get("steps_executed") or 0) * 10),
    )
    return result


def run_bounded_agent_loop(
    run_id: str,
    execution: Any = None,
    durable_checkpoint: dict[str, Any] | None = None,
    *,
    registry_factory: Any = None,
    provider_factory: Any = None,
) -> dict[str, Any]:
    started = time.monotonic()
    with get_connection() as connection:
        run_dict = fetch_agent_run_dict(connection, run_id)
        if run_dict["status"] in TERMINAL_AGENT_RUN_STATUSES:
            return _terminal_outcome(connection, run_dict)
        project = fetch_project_dict(connection, str(run_dict["project_id"]))
        ensure_real_project_for_agent(project)
        plan = parse_agent_plan(str(run_dict["plan_json"]))
        if not plan.get("user_confirmed"):
            return _stop_bounded_agent(
                connection,
                run_dict,
                plan,
                _build_agent_context(connection, run_dict, project, plan),
                _bounded_state(plan),
                execution=execution, reason="user confirmation is required before external or tool actions",
            )
        restore_bounded_checkpoint(plan, durable_checkpoint)
        state = _bounded_state(plan)
        budgets = _agent_budgets(state)
        prior_runtime_seconds = float(state.get("runtime_seconds_used") or 0.0)
        context = _build_agent_context(connection, run_dict, project, plan)
        resolved_registry_factory = registry_factory or build_agent_tool_registry
        resolved_provider_factory = provider_factory or get_model_provider
        registry = resolved_registry_factory(connection)
        validate_workflow_plan(plan, registered_tools=registry.names())
        state["action_mode"] = "model"
        for step in plan.get("steps", []) or []:
            if isinstance(step, dict) and step.get("status") == "running":
                step["status"] = "queued"

        while True:
            if execution is not None:
                execution.raise_if_cancelled()
            if agent_cancellation_requested(connection, run_id):
                mark_queued_agent_steps_cancelled(plan)
                persist_agent_run_progress(
                    connection,
                    run_id,
                    plan,
                    "cancelled",
                    outputs=context.outputs,
                    papers=context.papers,
                    artifacts=context.artifacts,
                    warnings=["Bounded Research Agent cancelled by user request."],
                    run_status_summary="cancelled: stopped at a tool boundary.",
                )
                return {"run_id": run_id, "status": "cancelled"}

            elapsed = prior_runtime_seconds + (time.monotonic() - started)
            state["runtime_seconds_used"] = round(elapsed, 3)
            if elapsed >= budgets.max_runtime_seconds:
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state,
                    execution=execution, reason="max_runtime_seconds budget reached",
                )
            last = state.get("last_observation") or {}
            if last.get("status") == "fatal_error":
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state, execution=execution,
                    reason=f"fatal tool error in {last.get('tool')}",
                )
            # A crash after the timeline checkpoint must resume at publication,
            # without spending another action or incorrectly hitting the step cap.
            if (context.outputs.get("update_timeline") or {}).get("tool_result_status") == "success":
                return _finalize_bounded_agent(
                    connection, run_dict, project, plan, context, execution=execution,
                )
            if int(state.get("steps_executed") or 0) >= budgets.max_steps:
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state,
                    execution=execution, reason="max_steps budget reached",
                )
            if (
                int(state.get("model_calls") or 0) >= budgets.max_model_calls
                and not state.get("pending_step_id")
                and not state.get("needs_plan_revision")
                and not state.get("needs_replan")
            ):
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state,
                    execution=execution, reason="max_model_calls budget reached",
                )
            current_cost = float(state.get("estimated_cost_usd") or 0.0)
            if budgets.max_cost_usd is not None and current_cost >= budgets.max_cost_usd:
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state,
                    execution=execution, reason="optional model cost budget reached",
                )
            if int(state.get("consecutive_failures") or 0) >= 3:
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state,
                    execution=execution, reason="consecutive tool failure limit reached",
                )

            eligible = _eligible_agent_tools(plan, context, registry)
            if not eligible and not state.get("needs_plan_revision"):
                if context.artifact_id:
                    return _finalize_bounded_agent(
                        connection, run_dict, project, plan, context, execution=execution,
                    )
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state,
                    execution=execution, reason=(
                        "no_reliable_hit: no eligible evidence-producing tool remains"
                    ),
                )

            observation = _agent_observation(state, context)
            if pending_id := state.get("pending_step_id"):
                # The action was already selected, audited and charged before the
                # checkpoint. Resume only that same uncommitted step.
                pending = next((s for s in plan["steps"] if s["id"] == pending_id), None)
                try:
                    if not pending or pending["status"] != "queued":
                        raise ValueError("stale pending step")
                    recovered = AgentActionDecision(
                        "tool", pending["tool"], arguments=pending.get("arguments") or {},
                        reasoning_summary="resume approved action",
                    )
                    _validate_runtime_decision(recovered, set(eligible))
                    if recovered.tool == searches.SEARCH:
                        searches.scoped_arguments(context, state, recovered.arguments, pending)
                except ValueError:
                    return _stop_bounded_agent(
                        connection, run_dict, plan, context, state, execution=execution,
                        reason="pending action no longer authorized",
                    )
                _run_tool_step(connection, run_dict, context, registry, execution, recovered,
                               observation, started, prior_runtime_seconds)
                continue
            provider = resolved_provider_factory()
            revision_handled = False
            if state.get("needs_plan_revision") or state.get("needs_replan"):
                if int(
                    state.get("plan_revision_count")
                    or state.get("replans")
                    or 0
                ) >= budgets.max_replans:
                    _append_agent_trace(
                        state,
                        observation=observation,
                        decision=None,
                        result={
                            "status": "blocked",
                            "summary": "max_plan_revisions budget reached",
                        },
                    )
                    return _stop_bounded_agent(
                        connection, run_dict, plan, context, state,
                        execution=execution, reason="max_plan_revisions budget reached",
                    )
                parent_id = state.pop("retry_parent", None)
                failed = next((s for s in plan["steps"] if s["id"] == parent_id), None)
                retry = (searches.authorize_attempt(plan, failed, "retry", failed.get("arguments", {}))
                         if failed else None)
                _attempt_plan_revision(
                    connection=connection,
                    execution=execution,
                    run_dict=run_dict,
                    plan=plan,
                    state=state,
                    context=context,
                    registry=registry,
                    provider=provider,
                    budgets=budgets,
                    observation=observation,
                    elapsed=elapsed,
                    trigger="retryable_tool_result",
                    attempt=retry,
                )
                revision_handled = True
                eligible = _eligible_agent_tools(plan, context, registry)
                observation = _agent_observation(state, context)
                if not eligible:
                    return _stop_bounded_agent(
                        connection, run_dict, plan, context, state,
                        execution=execution, reason="no_reliable_hit: plan revision left no eligible tool",
                    )
                if int(state.get("model_calls") or 0) >= budgets.max_model_calls:
                    return _stop_bounded_agent(
                        connection, run_dict, plan, context, state,
                        execution=execution, reason="max_model_calls budget reached after plan revision",
                    )
                elapsed = prior_runtime_seconds + time.monotonic() - started
                state["runtime_seconds_used"] = round(elapsed, 3)
                if (elapsed >= budgets.max_runtime_seconds or
                        (budgets.max_cost_usd is not None and state["estimated_cost_usd"] >= budgets.max_cost_usd)):
                    return _stop_bounded_agent(
                        connection, run_dict, plan, context, state, execution=execution,
                        reason="runtime or model cost budget reached after plan revision",
                    )
            descriptions = {
                item["name"]: item["description"]
                for item in registry.describe()
                if item.get("name") in eligible
            }
            allowed = [
                {"name": name, "description": descriptions.get(name, "")}
                for name in eligible
            ]
            state["model_calls"] = int(state.get("model_calls") or 0) + 1
            observation["eligible_tools"] = list(eligible)
            observation["remaining_budgets"] = _remaining_budgets(state, budgets, elapsed)
            supplement = False
            context.arguments = {}
            try:
                decision = provider.choose_next_action(
                    observation,
                    allowed,
                    _remaining_budgets(state, budgets, elapsed),
                )
                if decision.audit is not None:
                    insert_model_call_audit(
                        connection, project_id=str(run_dict["project_id"]),
                        run_id=run_id, audit=decision.audit.to_dict(),
                    )
                    state["estimated_cost_usd"] = round(
                        float(state["estimated_cost_usd"]) + float(decision.audit.estimated_cost_usd or 0), 8,
                    )
                _validate_runtime_decision(decision, set(eligible))
                if decision.tool == searches.SEARCH:
                    current = _step_for_tool(plan, decision.tool)
                    context.arguments = searches.scoped_arguments(context, state, decision.arguments, current)
                    supplement = current is None
            except Exception:
                state["runtime_seconds_used"] = round(prior_runtime_seconds + time.monotonic() - started, 3)
                rejection = {
                    "status": "fatal_error",
                    "summary": "model action rejected: invalid or out-of-scope action",
                }
                _append_agent_trace(
                    state,
                    observation=observation,
                    decision=None,
                    result=rejection,
                )
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state,
                    execution=execution, reason=rejection["summary"],
                )

            elapsed = prior_runtime_seconds + time.monotonic() - started
            state["runtime_seconds_used"] = round(elapsed, 3)
            if elapsed >= budgets.max_runtime_seconds:
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state,
                    execution=execution, reason="max_runtime_seconds budget reached after model action",
                )
            if budgets.max_cost_usd is not None and state["estimated_cost_usd"] >= budgets.max_cost_usd:
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state,
                    execution=execution, reason="optional model cost budget reached",
                )
            if supplement:
                parent = next(s for s in plan["steps"] if s["id"] == state["search_history"][-1]["step_id"])
                attempt = searches.authorize_attempt(plan, parent, "supplement", context.arguments)
                revision = _attempt_plan_revision(
                    connection=connection, execution=execution, run_dict=run_dict, plan=plan,
                    state=state, context=context, registry=registry, provider=provider, budgets=budgets,
                    observation=observation, elapsed=elapsed, trigger="evidence_gap", attempt=attempt,
                )
                if revision.validation_result["status"] != "accepted":
                    return _stop_bounded_agent(
                        connection, run_dict, plan, context, state,
                        execution=execution, reason="supplement revision rejected",
                    )
            elif decision.replan and not revision_handled:
                if int(
                    state.get("plan_revision_count")
                    or state.get("replans")
                    or 0
                ) >= budgets.max_replans:
                    _append_agent_trace(
                        state,
                        observation=observation,
                        decision=decision,
                        result={
                            "status": "blocked",
                            "summary": "max_plan_revisions budget reached",
                        },
                    )
                    return _stop_bounded_agent(
                        connection, run_dict, plan, context, state,
                        execution=execution, reason="max_plan_revisions budget reached",
                    )
                _attempt_plan_revision(
                    connection=connection,
                    execution=execution,
                    run_dict=run_dict,
                    plan=plan,
                    state=state,
                    context=context,
                    registry=registry,
                    provider=provider,
                    budgets=budgets,
                    observation=observation,
                    elapsed=elapsed,
                    trigger="model_requested_revision",
                    preferred_tool=decision.tool,
                )
                eligible = _eligible_agent_tools(plan, context, registry)
                try:
                    _validate_runtime_decision(decision, set(eligible))
                except ValueError as error:
                    state["last_observation"] = {
                        "status": "blocked",
                        "summary": f"revised plan rejected selected action: {error}",
                    }
                    continue

            # A model response (or revision) can itself exhaust the deadline.
            if budgets.max_cost_usd is not None and state["estimated_cost_usd"] >= budgets.max_cost_usd:
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state, execution=execution,
                    reason="optional model cost budget reached after plan revision",
                )
            elapsed = prior_runtime_seconds + time.monotonic() - started
            state["runtime_seconds_used"] = round(elapsed, 3)
            if elapsed >= budgets.max_runtime_seconds:
                reason = "max_runtime_seconds budget reached after model action"
                _append_agent_trace(
                    state, observation=observation, decision=decision,
                    result={"status": "blocked", "summary": reason},
                )
                return _stop_bounded_agent(
                    connection, run_dict, plan, context, state, execution=execution, reason=reason,
                )

            if decision.action == "fallback":
                state["action_mode"] = "fallback"
                state["fallback_reason"] = (
                    decision.audit.fallback_reason
                    if decision.audit is not None
                    else "provider_requested_fallback"
                )
                _append_agent_trace(
                    state,
                    observation=observation,
                    decision=decision,
                    result={"status": "partial", "summary": "deterministic fallback"},
                )
                plan["execution_mode"] = "deterministic_tool_graph"
                persist_agent_run_progress(
                    connection,
                    run_id,
                    plan,
                    "running", execution=execution,
                    outputs=context.outputs,
                    papers=context.papers,
                    artifacts=context.artifacts,
                    warnings=["Bounded action provider unavailable; deterministic fallback used."],
                    run_status_summary="running: deterministic fallback.",
                )
                _bounded_checkpoint(execution, plan, state, "fallback", 10)
                return {"run_id": run_id, "status": "running", "fallback": True}

            if decision.action == "finish":
                accepted = context.artifact_id is not None
                _append_agent_trace(
                    state, observation=observation, decision=decision,
                    result={"status": "success" if accepted else "blocked",
                            "summary": "finish" if accepted else "finish without save_artifact"},
                )
                if not accepted:
                    return _stop_bounded_agent(
                        connection, run_dict, plan, context, state,
                        execution=execution, reason="finish rejected: no verified save_artifact draft",
                    )
                return _finalize_bounded_agent(
                    connection, run_dict, project, plan, context, execution=execution,
                )

            if decision.tool == searches.SEARCH and context.arguments:
                step = _step_for_tool(plan, decision.tool)
                step["arguments"] = context.arguments
            _run_tool_step(
                connection, run_dict, context, registry, execution, decision,
                observation, started, prior_runtime_seconds,
            )


def run_agent_loop(
    run_id: str,
    execution: Any = None,
    durable_checkpoint: dict[str, Any] | None = None,
    *,
    registry_factory: Any = None,
    provider_factory: Any = None,
) -> dict[str, Any]:
    with get_connection() as connection:
        run_dict = fetch_agent_run_dict(connection, run_id)
        plan = parse_agent_plan(str(run_dict.get("plan_json") or "{}"))
        if run_dict["status"] in TERMINAL_AGENT_RUN_STATUSES:
            return _terminal_outcome(connection, run_dict)
        execution_mode = str(plan.get("execution_mode") or "deterministic_tool_graph")
    if execution_mode == "bounded_observe_reason_act":
        outcome = run_bounded_agent_loop(
            run_id,
            execution=execution,
            durable_checkpoint=durable_checkpoint,
            registry_factory=registry_factory,
            provider_factory=provider_factory,
        )
        if outcome.get("fallback"):
            if registry_factory is None:
                return run_deterministic_agent_loop(run_id, execution=execution)
            return run_deterministic_agent_loop(
                run_id, execution=execution, registry_factory=registry_factory
            )
        return outcome
    if registry_factory is None and not durable_checkpoint:
        return run_deterministic_agent_loop(run_id, execution=execution)
    return run_deterministic_agent_loop(
        run_id,
        execution=execution,
        durable_checkpoint=durable_checkpoint,
        registry_factory=registry_factory,
    )


def run_deterministic_agent_loop(
    run_id: str,
    execution: Any = None,
    *,
    registry_factory: Any = None,
    durable_checkpoint: dict[str, Any] | None = None,
) -> dict:
    started = time.monotonic()
    with get_connection() as connection:
        run = fetch_agent_run_dict(connection, run_id)
        if run["status"] in TERMINAL_AGENT_RUN_STATUSES:
            return _terminal_outcome(connection, run)
        project = fetch_project_dict(connection, run["project_id"])
        ensure_real_project_for_agent(project)
        plan = parse_agent_plan(run["plan_json"])
        restore_bounded_checkpoint(plan, durable_checkpoint)
        state = _bounded_state(plan)
        budgets = _agent_budgets(state)
        prior = float(state.get("runtime_seconds_used") or 0.0)
        context = _build_agent_context(connection, run, project, plan)
        registry = (registry_factory or build_agent_tool_registry)(connection)
        steps = validate_workflow_plan(plan, registered_tools=registry.names())
        state.setdefault("action_mode", "local")
        if not plan.get("user_confirmed"):
            return _stop_bounded_agent(
                connection, run, plan, context, state, execution=execution, reason="user confirmation required",
            )
        for step in steps:
            if step["status"] == "running":
                step["status"] = "queued"

        while True:
            if execution is not None:
                execution.raise_if_cancelled()
            if agent_cancellation_requested(connection, run_id):
                mark_queued_agent_steps_cancelled(plan)
                persist_agent_run_progress(connection, run_id, plan, "cancelled")
                return {"run_id": run_id, "status": "cancelled"}
            elapsed = prior + time.monotonic() - started
            state["runtime_seconds_used"] = round(elapsed, 3)
            if elapsed >= budgets.max_runtime_seconds:
                return _stop_bounded_agent(
                    connection, run, plan, context, state, execution=execution, reason="max_runtime_seconds budget reached",
                )
            last = state.get("last_observation") or {}
            if last.get("status") == "fatal_error":
                return _stop_bounded_agent(
                    connection, run, plan, context, state, execution=execution,
                    reason=f"fatal tool error in {last.get('tool')}",
                )
            if (context.outputs.get("update_timeline") or {}).get("tool_result_status") == "success":
                break
            if state["steps_executed"] >= budgets.max_steps:
                return _stop_bounded_agent(
                    connection, run, plan, context, state, execution=execution, reason="max_steps budget reached",
                )
            if state.get("retry_parent"):
                if state["plan_revision_count"] >= budgets.max_replans:
                    return _stop_bounded_agent(
                        connection, run, plan, context, state, execution=execution,
                        reason="max_plan_revisions budget reached",
                    )
                parent_id = state.pop("retry_parent")
                parent = next(s for s in plan["steps"] if s["id"] == parent_id)
                retry = searches.authorize_attempt(plan, parent, "retry", parent.get("arguments", {}))
                _attempt_plan_revision(
                    connection=connection, execution=execution, run_dict=run, plan=plan, state=state,
                    context=context, registry=registry, provider=None, budgets=budgets, elapsed=elapsed,
                    observation=_agent_observation(state, context), trigger="local_retry", attempt=retry,
                )
            eligible = _eligible_agent_tools(plan, context, registry)
            if not eligible:
                break
            decision = AgentActionDecision("tool", eligible[0], reasoning_summary="deterministic tool order")
            result = _run_tool_step(
                connection, run, context, registry, execution, decision,
                _agent_observation(state, context), started, prior,
            )
            if result.status == "retryable_error" and execution is not None:
                # The committed failed observation survives a durable retry.
                raise RuntimeError(result.summary)
            if result.status in {"retryable_error", "fatal_error"}:
                return _stop_bounded_agent(
                    connection, run, plan, context, state, execution=execution,
                    reason=f"{result.tool}: {result.status}: {result.summary}",
                )
        return _finalize_bounded_agent(connection, run, project, plan, context, execution=execution)


def run_agent_job(
    job: DurableJob,
    execution: Any,
) -> dict:
    return run_agent_loop(
        job.id,
        execution=execution,
        durable_checkpoint=job.checkpoint,
    )


def persist_agent_job_failure(
    job: DurableJob,
    error: object,
) -> None:
    if job.job_type != "agent_run":
        return
    with get_connection() as connection:
        run_dict = _active_run_for_callback(connection, job.id)
        if run_dict is None:
            return
        plan = parse_agent_plan(run_dict["plan_json"])
        for step in plan.get("steps", []) or []:
            if (
                isinstance(step, dict)
                and step.get("status") == "running"
            ):
                step["status"] = "failed"
                break
        _mark_remaining_steps(plan, "blocked")
        persist_agent_run_progress(
            connection,
            job.id,
            plan,
            "failed",
            warnings=[
                "Bounded Research Agent run exhausted retries: "
                f"{error}"
            ],
            run_status_summary=(
                f"failed after {job.attempts}/"
                f"{job.max_attempts} attempts: {error}"
            ),
            commit=False,
        )
        insert_tool_event(
            connection,
            str(run_dict["session_id"]),
            "agent.execute",
            "failed",
            str(error)[:500],
            utc_now(),
        )


def persist_agent_job_cancellation(job: DurableJob) -> None:
    if job.job_type != "agent_run":
        return
    with get_connection() as connection:
        run_dict = _active_run_for_callback(connection, job.id)
        if run_dict is None:
            return
        plan = parse_agent_plan(run_dict["plan_json"])
        mark_queued_agent_steps_cancelled(plan)
        persist_agent_run_progress(
            connection,
            job.id,
            plan,
            "cancelled",
            warnings=[
                "Bounded Research Agent run cancelled "
                "by durable worker request."
            ],
            run_status_summary=(
                "cancelled: stopped at a durable tool boundary."
            ),
        )


def get_agent_run_status(run_id: str) -> AgentRunStatusResponse:
    with get_connection() as connection:
        run_dict = fetch_agent_run_dict(connection, run_id)
        return agent_status_response_from_run(
            connection,
            run_dict,
        )


def cancel_agent_run(run_id: str) -> AgentRunStatusResponse:
    cancelled_at = utc_now()
    should_cancel_job = False
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        run_dict = fetch_agent_run_dict(connection, run_id)
        plan = parse_agent_plan(run_dict["plan_json"])
        status = str(run_dict["status"])
        if status in TERMINAL_AGENT_RUN_STATUSES:
            return agent_status_response_from_run(
                connection,
                run_dict,
            )
        if status == "planned":
            mark_queued_agent_steps_cancelled(plan)
            persist_agent_run_progress(
                connection,
                run_id,
                plan,
                "cancelled",
                warnings=[
                    "Bounded Research Agent run cancelled before execution."
                ],
                run_status_summary=(
                    "cancelled: stopped before execution."
                ),
                commit=False,
            )
        else:
            should_cancel_job = True
            request_agent_cancellation(
                connection,
                run_id=run_id,
                requested_at=cancelled_at,
            )
            plan["warnings"] = unique_strings(
                [
                    *(plan.get("warnings", []) or []),
                    (
                        "Cancellation requested; current tool "
                        "will finish before stopping."
                    ),
                ]
            )
            plan["run_status_summary"] = (
                "running: cancellation requested; "
                "waiting for current tool to finish."
            )
            plan["updated_at"] = cancelled_at
            update_agent_plan(
                connection,
                run_id=run_id,
                plan=plan,
                updated_at=cancelled_at,
            )
        insert_tool_event(
            connection,
            run_dict["session_id"],
            "agent.cancel",
            "running" if status == "running" else "cancelled",
            (
                "已请求取消 Bounded Research Agent run；"
                "当前 tool 结束后会停止后续步骤。"
                if status == "running"
                else "已取消尚未开始执行的 Bounded Research Agent run。"
            ),
            cancelled_at,
        )
        connection.commit()
    if should_cancel_job:
        cancelled_job = cancel_job(run_id)
        if (
            cancelled_job is not None
            and cancelled_job.status == "cancelled"
        ):
            persist_agent_job_cancellation(cancelled_job)
    with get_connection() as connection:
        return agent_status_response_from_run(
            connection,
            fetch_agent_run_dict(connection, run_id),
        )


def execute_agent_run(
    run_id: str,
    payload: AgentExecuteRequest,
) -> AgentExecuteResponse:
    if not payload.confirmed:
        raise HTTPException(
            status_code=400,
            detail=(
                "Bounded Research Agent run execution "
                "requires confirmation"
            ),
        )

    now = utc_now()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        run_dict = fetch_agent_run_dict(connection, run_id)
        project = fetch_project_dict(
            connection,
            run_dict["project_id"],
        )
        ensure_real_project_for_agent(project)
        if str(run_dict["status"]) in {
            "running",
            *TERMINAL_AGENT_RUN_STATUSES,
        }:
            return execute_response_from_status(
                agent_status_response_from_run(
                    connection,
                    run_dict,
                )
            )

        plan = parse_agent_plan(run_dict["plan_json"])
        plan["user_confirmed"] = True
        mark_agent_run_running(
            connection,
            run_id=run_id,
            started_at=now,
        )
        insert_tool_event(
            connection,
            run_dict["session_id"],
            "agent.execute",
            "running",
            (
                "Bounded Research Agent 已启动；前端将通过轮询刷新 "
                "tool timeline、artifact 和 workflow steps。"
            ),
            now,
        )
        persist_agent_run_progress(
            connection,
            run_id,
            plan,
            "running",
            commit=False,
        )
        enqueue_job(
            job_id=run_id,
            project_id=str(run_dict["project_id"]),
            session_id=str(run_dict["session_id"]),
            job_type="agent_run",
            payload={"run_id": run_id},
            dedupe_key=f"agent_run:{run_id}",
            connection=connection,
        )

    with get_connection() as connection:
        return execute_response_from_status(
            agent_status_response_from_run(
                connection,
                fetch_agent_run_dict(connection, run_id),
            )
        )
