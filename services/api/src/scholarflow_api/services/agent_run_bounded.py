"""One model-directed action, including recovery, revision and provider fallback."""
from __future__ import annotations

from collections.abc import Callable

from scholarflow_api.agent_core import AgentActionDecision
from scholarflow_api.services import agent_search_attempts as searches
from scholarflow_api.services.agent_run_actions import _validate_runtime_decision, record_model_audit
from scholarflow_api.services.agent_run_loop import RunLoop
from scholarflow_api.services.agent_run_progress import persist_agent_run_progress
from scholarflow_api.services.agent_run_state import (
    _agent_observation, _append_agent_trace, _bounded_checkpoint, _remaining_budgets, _step_for_tool,
)


def _fallback(loop: RunLoop, decision: AgentActionDecision, observation: dict) -> dict:
    state, context, plan = loop.state, loop.context, loop.context.plan
    connection, run_id, execution = loop.connection, context.run_id, loop.execution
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
        "running", execution=execution, commit=True,
        outputs=context.outputs,
        papers=context.papers,
        artifacts=context.artifacts,
        warnings=["Bounded action provider unavailable; deterministic fallback used."],
        run_status_summary="running: deterministic fallback.",
    )
    _bounded_checkpoint(execution, plan, state, "fallback", 10)
    return {"run_id": run_id, "status": "running", "fallback": True}


def _revision_limit(loop: RunLoop, observation: dict, decision: AgentActionDecision | None) -> dict:
    reason = "max_plan_revisions budget reached"
    _append_agent_trace(
        loop.state, observation=observation, decision=decision, result={"status": "blocked", "summary": reason},
    )
    return loop.stop(reason)


def bounded_step(loop: RunLoop, elapsed: float, *, provider_factory: Callable) -> dict | None:
    state, context, plan, budgets = loop.state, loop.context, loop.context.plan, loop.budgets
    if (
        int(state.get("model_calls") or 0) >= budgets.max_model_calls
        and not state.get("pending_step_id")
        and not state.get("needs_plan_revision")
        and not state.get("needs_replan")
    ):
        return loop.stop("max_model_calls budget reached")
    if loop.cost_exhausted():
        return loop.stop("optional model cost budget reached")
    if int(state.get("consecutive_failures") or 0) >= 3:
        return loop.stop("consecutive tool failure limit reached")

    eligible = loop.eligible()
    if not eligible and not state.get("needs_plan_revision"):
        if context.artifact_id:
            return loop.finalize()
        return loop.stop("no_reliable_hit: no eligible evidence-producing tool remains")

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
            return loop.stop("pending action no longer authorized")
        loop.run_tool(recovered, observation)
        return None
    provider = provider_factory()
    revision_handled = False
    if state.get("needs_plan_revision") or state.get("needs_replan"):
        if loop.revisions_exhausted():
            return _revision_limit(loop, observation, None)
        loop.revise("retryable_tool_result", provider, observation, elapsed)
        revision_handled = True
        eligible = loop.eligible()
        observation = _agent_observation(state, context)
        if not eligible:
            return loop.stop("no_reliable_hit: plan revision left no eligible tool")
        if int(state.get("model_calls") or 0) >= budgets.max_model_calls:
            return loop.stop("max_model_calls budget reached after plan revision")
        elapsed = loop.elapsed()
        if elapsed >= budgets.max_runtime_seconds or loop.cost_exhausted():
            return loop.stop("runtime or model cost budget reached after plan revision")
    descriptions = {
        item["name"]: item["description"]
        for item in loop.registry.describe()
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
        record_model_audit(loop.connection, loop.run, state, decision.audit)
        _validate_runtime_decision(decision, set(eligible))
        if decision.tool == searches.SEARCH:
            current = _step_for_tool(plan, decision.tool)
            context.arguments = searches.scoped_arguments(context, state, decision.arguments, current)
            supplement = current is None
    except Exception:
        loop.elapsed()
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
        return loop.stop(rejection["summary"])

    elapsed = loop.elapsed()
    if elapsed >= budgets.max_runtime_seconds:
        return loop.stop("max_runtime_seconds budget reached after model action")
    if loop.cost_exhausted():
        return loop.stop("optional model cost budget reached")
    if supplement:
        parent = next(s for s in plan["steps"] if s["id"] == state["search_history"][-1]["step_id"])
        attempt = searches.authorize_attempt(plan, parent, "supplement", context.arguments)
        revision = loop.revise("evidence_gap", provider, observation, elapsed, attempt=attempt)
        if revision.validation_result["status"] != "accepted":
            return loop.stop("supplement revision rejected")
    elif decision.replan and not revision_handled:
        if loop.revisions_exhausted():
            return _revision_limit(loop, observation, decision)
        loop.revise("model_requested_revision", provider, observation, elapsed, preferred_tool=decision.tool)
        eligible = loop.eligible()
        try:
            _validate_runtime_decision(decision, set(eligible))
        except ValueError as error:
            state["last_observation"] = {
                "status": "blocked",
                "summary": f"revised plan rejected selected action: {error}",
            }
            return None

    # A model response (or revision) can itself exhaust the deadline.
    if loop.cost_exhausted():
        return loop.stop("optional model cost budget reached after plan revision")
    elapsed = loop.elapsed()
    if elapsed >= budgets.max_runtime_seconds:
        reason = "max_runtime_seconds budget reached after model action"
        _append_agent_trace(
            state, observation=observation, decision=decision,
            result={"status": "blocked", "summary": reason},
        )
        return loop.stop(reason)

    if decision.action == "fallback":
        return _fallback(loop, decision, observation)

    if decision.action == "finish":
        accepted = context.artifact_id is not None
        _append_agent_trace(
            state, observation=observation, decision=decision,
            result={"status": "success" if accepted else "blocked",
                    "summary": "finish" if accepted else "finish without save_artifact"},
        )
        if not accepted:
            return loop.stop("finish rejected: no verified save_artifact draft")
        return loop.finalize()

    if decision.tool == searches.SEARCH and context.arguments:
        step = _step_for_tool(plan, decision.tool)
        step["arguments"] = context.arguments
    loop.run_tool(decision, observation)
    return None
