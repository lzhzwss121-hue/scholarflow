"""Persist a run snapshot. Only a completed checkpoint owns a mid-loop commit."""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from scholarflow_api.api_helpers import build_warning_summary_metrics, collect_agent_summary_metrics, output_summary
from scholarflow_api.database import utc_now
from scholarflow_api.jobs.models import JobCancelled, LeaseLost
from scholarflow_api.repositories.agent_run_repository import fetch_agent_run, update_agent_run_progress
from scholarflow_api.services.agent_run_projection import (
    TERMINAL_AGENT_RUN_STATUSES, _evidence_status, agent_run_summary, agent_workflow_steps,
    current_agent_tool, serialize_artifact_refs, serialize_workflow_steps,
)
from scholarflow_api.services.agent_run_state import _bounded_state, _restored_tool_outputs
from scholarflow_api.services.workflow_response import unique_strings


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
               AND session_id IS ? AND job_type='agent_run'
               AND status='running' AND lease_owner=? AND lease_until > ?""",
            (run_id, row["project_id"], row["session_id"], execution.worker_id, utc_now()),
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
    """Keep the legacy commit default; command and terminal transactions pass commit=False."""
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
