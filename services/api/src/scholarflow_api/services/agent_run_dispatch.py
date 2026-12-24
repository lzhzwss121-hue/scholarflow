"""Execute one authorized step with an intent checkpoint and atomic result checkpoint."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import HTTPException

from scholarflow_api.agent_core import AgentActionDecision, ToolContext, ToolResult, qualify_tool_result
from scholarflow_api.api_helpers import mark_plan_step_by_id
from scholarflow_api.database import utc_now
from scholarflow_api.jobs.models import JobCancelled, LeaseLost
from scholarflow_api.repositories.agent_run_repository import agent_cancellation_requested
from scholarflow_api.repositories.tool_event_repository import insert_tool_event
from scholarflow_api.services import agent_search_attempts as searches
from scholarflow_api.services.agent_report_service import report_row
from scholarflow_api.services.agent_run_progress import persist_agent_run_progress
from scholarflow_api.services.agent_run_state import (
    _append_agent_trace, _apply_tool_result, _bounded_checkpoint, _bounded_state, _step_for_tool,
)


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


def _run_tool_step(
    connection: Any, run_dict: dict, context: ToolContext, registry: Any,
    execution: Any, decision: AgentActionDecision, observation: dict, update_elapsed: Callable[[], float],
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
        "running", execution=execution, commit=True,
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
    update_elapsed()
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
        "running", execution=execution, commit=True,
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
