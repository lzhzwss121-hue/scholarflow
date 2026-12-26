"""Pure Agent read models. Report ownership and intermediate rows are resolved by the caller."""
from __future__ import annotations

from copy import deepcopy

from scholarflow_api.agent_core import BOUNDED_AGENT_LABEL
from scholarflow_api.api_helpers import artifact_ref, infer_agent_paper_count
from scholarflow_api.literature import LOW_RECALL_THRESHOLD
from scholarflow_api.schemas import (
    AgentExecuteResponse, AgentRunStatusResponse, Artifact, ArtifactRef, WorkflowStepState,
)
from scholarflow_api.services import agent_search_attempts as searches
from scholarflow_api.services.workflow_response import (
    direction_step_status, experiment_step_status, gap_evidence_summary, literature_step_status,
    make_artifact_refs, memory_step_status, unique_strings, workflow_step_state,
)


TERMINAL_AGENT_RUN_STATUSES = frozenset({
    "completed",
    "completed_with_warnings",
    "partial",
    "failed",
    "cancelled",
})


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


def project_run_status(
    run_dict: dict, plan: dict, *, report_status: str, artifact_dict: dict | None,
    artifact_refs_payload: list[dict],
) -> AgentRunStatusResponse:
    # Never downgrade the stored object against which report identity was checked.
    plan = deepcopy(plan)
    steps = (
        plan.get("steps")
        if isinstance(plan.get("steps"), list)
        else []
    )
    artifact = Artifact.model_validate(artifact_dict) if artifact_dict else None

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
        budget_usage=status.budget_usage,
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
