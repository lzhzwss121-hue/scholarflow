"""Agent execution state, persisted observations and monotone checkpoint recovery."""
from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime
from math import isfinite
from typing import Any

from scholarflow_api.agent_core import (
    AgentActionDecision, AgentBudgets, ToolContext, ToolResult, sanitize_agent_payload,
)
from scholarflow_api.api_helpers import infer_tool_summary_metrics, mark_plan_step_by_id
from scholarflow_api.database import utc_now
from scholarflow_api.services import agent_search_attempts as searches
from scholarflow_api.services.agent_report_service import report_row, saved_report_id
from scholarflow_api.services.agent_run_projection import TERMINAL_AGENT_RUN_STATUSES, _restored_decision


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
    state["replans"] = state["plan_revision_count"] = _revision_count(state)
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


def _revision_count(state: dict) -> int:
    return max(int(state.get(key) or 0) for key in ("plan_revision_count", "replans"))


def _checkpoint_extends(plan: dict, saved: dict, current: dict, candidate: dict) -> bool:
    """A larger counter alone cannot replace a different, newer or finished history."""
    if plan.get("status") in TERMINAL_AGENT_RUN_STATUSES:
        return False
    if plan.get("updated_at") and saved.get("updated_at"):
        try:
            if datetime.fromisoformat(saved["updated_at"]) < datetime.fromisoformat(plan["updated_at"]):
                return False
        except (ValueError, TypeError):
            return False
    if saved.get("execution_mode") and plan.get("execution_mode") not in (None, saved["execution_mode"]):
        return False
    for key in ("steps_executed", "model_calls", "replans", "plan_revision_count"):
        value = candidate.get(key, 0)
        if type(value) is not int or value < 0:
            return False
    for key in ("runtime_seconds_used", "estimated_cost_usd"):
        value = candidate.get(key, 0)
        if type(value) not in (int, float) or not isfinite(value) or value < 0:
            return False
    if not isinstance(candidate.get("trace", []), list):
        return False
    previous = (int(current.get("steps_executed") or 0), _revision_count(current), len(current.get("trace") or []))
    incoming = (int(candidate.get("steps_executed") or 0), _revision_count(candidate), len(candidate.get("trace") or []))
    if incoming <= previous or any(new < old for new, old in zip(incoming, previous)):
        return False
    for key in ("search_history", "revision_history", "trace"):
        prefix, snapshot = current.get(key) or [], candidate.get(key, [])
        if not isinstance(snapshot, list) or len(snapshot) < len(prefix):
            return False
        if any(not isinstance(row, dict) for row in snapshot):
            return False
        for old, new in zip(prefix, snapshot):
            if not isinstance(old, dict) or not isinstance(new, dict):
                return False
            if key == "trace" and old != new:
                return False
            # A later tool can fill an empty stop reason or add execution
            # markers, but cannot change an observed query or an applied vote.
            if any(new.get(k) != v for k, v in old.items()
                   if not (key == "search_history" and k == "stop_reason" and not v)):
                return False
    if "steps" in saved or plan.get("steps"):
        if "steps" not in saved:
            return False
        if not isinstance(saved["steps"], list):
            return False
        by_id = {s["id"]: s for s in saved["steps"]
                 if isinstance(s, dict) and isinstance(s.get("id"), str) and s["id"]}
        if len(by_id) != len(saved["steps"]):
            return False
        # The service commits the authorization *before* a worker snapshot.
        # Recovery can advance an existing step but cannot mint another one.
        if len(by_id) != len(plan.get("steps") or []):
            return False
        for step in plan.get("steps") or []:
            other = by_id.get(step.get("id"))
            if not other:
                return False
            if any(step.get(k) != other.get(k) for k in ("tool", "attempt_of", "kind", "revision_id")):
                return False
            if step.get("status") in {"queued", "running"}:
                continue
            if any(step.get(k) != other.get(k) for k in ("status", "metrics")):
                return False
    return True


def restore_bounded_checkpoint(plan: dict[str, Any], durable_checkpoint: dict[str, Any] | None) -> None:
    if not isinstance(durable_checkpoint, dict):
        return
    saved = durable_checkpoint.get("plan")
    if not isinstance(saved, dict) or any(
        not plan.get(key) or saved.get(key) != plan[key] for key in ("run_id", "project_id")
    ):
        return
    candidate = durable_checkpoint.get("bounded_agent")
    embedded = saved.get("bounded_agent")
    if not isinstance(candidate, dict):
        candidate = embedded
    elif isinstance(embedded, dict) and candidate != embedded:
        return  # Torn snapshot: never combine counters and plan from different commits.
    if not isinstance(candidate, dict):
        return
    current = plan.get("bounded_agent") or {}
    if not _checkpoint_extends(plan, saved, current, candidate):
        return
    current = _bounded_state(plan)
    restored = deepcopy(candidate)
    # Limits come from the database, not a job snapshot. Older snapshots may
    # have only one of the two revision counters. Never grant a fresh budget.
    restored["budgets"] = current["budgets"]
    for key in ("model_calls", "runtime_seconds_used", "estimated_cost_usd"):
        restored[key] = max(current.get(key) or 0, candidate.get(key) or 0)
    restored["replans"] = restored["plan_revision_count"] = max(_revision_count(current), _revision_count(candidate))
    plan["bounded_agent"] = restored
    for key in (
        "steps", "tool_outputs", "papers", "artifact_refs", "report_status",
        "summary_metrics", "workflow_steps", "warnings", "current_tool",
    ):
        if key in saved:
            plan[key] = deepcopy(saved[key])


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
    plan.setdefault("execution_mode", "deterministic_tool_graph")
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
    pending = (plan.get("bounded_agent") or {}).get("pending_step_id")
    return next(
        (
            step for step in plan.get("steps", []) or []
            if isinstance(step, dict) and str(step.get("tool") or "") == tool_name
            and (not pending or step.get("id") == pending)
            and step.get("status") in {"queued", "running"}
        ),
        None,
    )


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
    mark_plan_step_by_id(plan, context.step_id, step_status, metrics)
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


def parse_agent_plan(value: str) -> dict:
    try:
        parsed = json.loads(value or "{}")
    except json.JSONDecodeError:
        parsed = {}
    return parsed if isinstance(parsed, dict) else {}
