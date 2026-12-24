"""Determine available tools and persist approved or rejected plan revisions."""
from __future__ import annotations

from typing import Any

from scholarflow_api.agent_core import (
    AgentActionDecision, AgentBudgets, ModelCallAudit, PlanRevisionCandidate, ToolContext, validate_agent_action_fields,
)
from scholarflow_api.database import utc_now
from scholarflow_api.repositories.agent_run_repository import insert_model_call_audit
from scholarflow_api.repositories.plan_revision_repository import insert_plan_revision
from scholarflow_api.repositories.tool_event_repository import insert_tool_event
from scholarflow_api.services import agent_search_attempts as searches
from scholarflow_api.services.agent_run_progress import persist_agent_run_progress
from scholarflow_api.services.agent_run_state import _bounded_checkpoint, _remaining_budgets, _revision_count, _step_for_tool
from scholarflow_api.services.plan_revision_service import (
    apply_accepted_plan_revision, build_plan_revision, deterministic_revision_candidate, remaining_plan_steps,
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


def _validate_runtime_decision(
    decision: AgentActionDecision,
    eligible_tools: set[str],
) -> None:
    validate_agent_action_fields(decision.action, decision.tool, decision.arguments, decision.replan, eligible_tools)
    if decision.action == "fallback" and decision.audit and decision.audit.response_status == "invalid_response":
        raise ValueError("invalid_provider_action")


def record_model_audit(connection: Any, run: dict, state: dict, audit: ModelCallAudit | None) -> str | None:
    if audit is None:
        return None
    request_id = insert_model_call_audit(
        connection, project_id=str(run["project_id"]), run_id=str(run["id"]), audit=audit.to_dict(),
    )
    state["estimated_cost_usd"] = round(
        float(state.get("estimated_cost_usd") or 0) + float(audit.estimated_cost_usd or 0), 8,
    )
    return request_id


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
            candidate = None
            fallback_reason = "invalid_plan_revision_candidate"
    else:
        fallback_reason = (
            "max_model_calls_budget_reached"
            if callable(proposal)
            else "provider_has_no_plan_revision"
        )

    model_request_id = record_model_audit(connection, run_dict, state, candidate.audit if candidate else None)
    if candidate is not None and candidate.audit is not None:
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
        revision_attempts=_revision_count(state),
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
        count = _revision_count(state) + 1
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
        execution=execution, commit=True,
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
