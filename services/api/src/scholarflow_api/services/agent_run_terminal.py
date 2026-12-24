"""Terminal transitions. The outer get_connection commits all effects or rolls them back together."""
from __future__ import annotations

from typing import Any

from scholarflow_api.agent_core import ToolContext
from scholarflow_api.agent_search_scope import unresolved_measurements
from scholarflow_api.database import get_connection, utc_now
from scholarflow_api.jobs.models import DurableJob
from scholarflow_api.repositories.agent_run_repository import agent_cancellation_requested, update_project_stage
from scholarflow_api.repositories.tool_event_repository import insert_tool_event
from scholarflow_api.services.agent_report_service import publish_report, report_row, resolve_report, saved_report_id
from scholarflow_api.services.agent_run_progress import (
    _guard_agent_write, fetch_agent_run_dict, persist_agent_run_progress,
)
from scholarflow_api.services.agent_run_projection import TERMINAL_AGENT_RUN_STATUSES, _evidence_status, agent_run_summary
from scholarflow_api.services.agent_run_state import _bounded_state, parse_agent_plan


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
        connection, run_dict["id"], plan, "partial", execution=execution, commit=False,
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
        return cancel_run(connection, run_id, plan)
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
    return {"run_id": run_id, "status": final_status, "artifact_id": draft_id}


def mark_queued_agent_steps_cancelled(plan: dict) -> None:
    _mark_remaining_steps(plan, "cancelled")


def cancel_run(
    connection: Any, run_id: str, plan: dict, *, context: ToolContext | None = None,
    warning: str = "", summary: str | None = None,
) -> dict:
    """Caller owns the transaction (including any cancellation event)."""
    mark_queued_agent_steps_cancelled(plan)
    persist_agent_run_progress(
        connection, run_id, plan, "cancelled", commit=False,
        outputs=context.outputs if context else None, papers=context.papers if context else None,
        artifacts=context.artifacts if context else None,
        warnings=[warning] if warning else [], run_status_summary=summary,
    )
    return {"run_id": run_id, "status": "cancelled"}


def _active_run_for_callback(
    connection: Any, run_id: str, job: DurableJob | None, status: str,
) -> dict | None:
    """Check the durable outcome under the same write lock as the domain transition."""
    connection.execute("BEGIN IMMEDIATE")
    run = fetch_agent_run_dict(connection, run_id)
    if run["status"] in TERMINAL_AGENT_RUN_STATUSES:
        return None
    if job is not None:
        if (job.status != status or job.project_id != run["project_id"]
                or job.session_id != run["session_id"]):
            return None
        current = connection.execute(
            """SELECT 1 FROM jobs WHERE id=? AND job_type='agent_run'
               AND project_id=? AND session_id IS ? AND status=? AND attempts=?""",
            (run_id, job.project_id, job.session_id, status, job.attempts),
        ).fetchone()
        if not current:
            return None
    return run


def record_failure(run_id: str, error: object, job: DurableJob | None = None) -> None:
    with get_connection() as connection:
        run = _active_run_for_callback(connection, run_id, job, "failed")
        if run is None:
            return
        plan = parse_agent_plan(run["plan_json"])
        for step in plan.get("steps") or []:
            if isinstance(step, dict) and step.get("status") == "running":
                step["status"] = "failed"
                break
        if job is not None:
            _mark_remaining_steps(plan, "blocked")
            warning = f"Bounded Research Agent run exhausted retries: {error}"
            summary = f"failed after {job.attempts}/{job.max_attempts} attempts: {error}"
        else:
            warning = f"Bounded Research Agent run failed: {error}"
            summary = f"failed: {error}"
        persist_agent_run_progress(
            connection, run_id, plan, "failed", commit=False, warnings=[warning], run_status_summary=summary,
        )
        insert_tool_event(connection, run["session_id"], "agent.execute", "failed", str(error)[:500], utc_now())


def persist_agent_job_failure(job: DurableJob, error: object) -> None:
    if job.job_type == "agent_run":
        record_failure(job.id, error, job)


def persist_agent_job_cancellation(job: DurableJob) -> None:
    if job.job_type != "agent_run":
        return
    with get_connection() as connection:
        run = _active_run_for_callback(connection, job.id, job, "cancelled")
        if run is not None:
            cancel_run(
                connection, job.id, parse_agent_plan(run["plan_json"]),
                warning="Bounded Research Agent run cancelled by durable worker request.",
                summary="cancelled: stopped at a durable tool boundary.",
            )
