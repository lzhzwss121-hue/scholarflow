"""Run lifecycle shared by model selection and deterministic tool order."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from scholarflow_api.agent_core import AgentActionDecision, AgentBudgets, ToolContext, ToolResult, validate_workflow_plan
from scholarflow_api.api_helpers import fetch_project_dict
from scholarflow_api.database import get_connection
from scholarflow_api.repositories.agent_run_repository import agent_cancellation_requested
from scholarflow_api.services import agent_search_attempts as searches
from scholarflow_api.services.agent_plan_service import ensure_real_project_for_agent
from scholarflow_api.services.agent_run_actions import _attempt_plan_revision, _eligible_agent_tools
from scholarflow_api.services.agent_run_dispatch import _run_tool_step
from scholarflow_api.services.agent_run_progress import fetch_agent_run_dict
from scholarflow_api.services.agent_run_projection import TERMINAL_AGENT_RUN_STATUSES
from scholarflow_api.services.agent_run_state import (
    _agent_budgets, _bounded_state, _build_agent_context, _revision_count, parse_agent_plan, restore_bounded_checkpoint,
)
from scholarflow_api.services.agent_run_terminal import (
    _finalize_bounded_agent, _stop_bounded_agent, _terminal_outcome, cancel_run,
)


@dataclass
class RunLoop:
    connection: Any
    run: dict
    context: ToolContext
    state: dict
    budgets: AgentBudgets
    registry: Any
    execution: Any
    started: float
    prior: float
    clock: Callable[[], float]

    def elapsed(self) -> float:
        seconds = self.prior + (self.clock() - self.started)
        self.state["runtime_seconds_used"] = round(seconds, 3)
        return seconds

    def cost_exhausted(self) -> bool:
        limit = self.budgets.max_cost_usd
        return limit is not None and float(self.state["estimated_cost_usd"]) >= limit

    def revisions_exhausted(self) -> bool:
        return _revision_count(self.state) >= self.budgets.max_replans

    def eligible(self) -> list[str]:
        return _eligible_agent_tools(self.context.plan, self.context, self.registry)

    def run_tool(self, decision: AgentActionDecision, observation: dict) -> ToolResult:
        return _run_tool_step(
            self.connection, self.run, self.context, self.registry, self.execution,
            decision, observation, self.elapsed,
        )

    def revise(
        self, trigger: str, provider: Any, observation: dict, elapsed: float,
        *, preferred_tool: str = "", attempt: dict | None = None,
    ) -> Any:
        plan = self.context.plan
        if trigger in {"retryable_tool_result", "local_retry"}:
            parent_id = self.state.pop("retry_parent", None)
            parent = next((s for s in plan["steps"] if s["id"] == parent_id), None)
            if parent:
                attempt = searches.authorize_attempt(plan, parent, "retry", parent.get("arguments", {}))
        return _attempt_plan_revision(
            connection=self.connection, execution=self.execution, run_dict=self.run, plan=plan,
            state=self.state, context=self.context, registry=self.registry, provider=provider,
            budgets=self.budgets, observation=observation, elapsed=elapsed, trigger=trigger,
            preferred_tool=preferred_tool, attempt=attempt,
        )

    def stop(self, reason: str) -> dict:
        return _stop_bounded_agent(
            self.connection, self.run, self.context.plan, self.context, self.state,
            execution=self.execution, reason=reason,
        )

    def finalize(self) -> dict:
        return _finalize_bounded_agent(
            self.connection, self.run, self.context.project, self.context.plan, self.context, execution=self.execution,
        )

    def advance(self, strategy: Callable[[RunLoop, float], dict | None]) -> dict:
        """A strategy returns None for another step, or a terminal/fallback outcome."""
        while True:
            if self.execution is not None:
                self.execution.raise_if_cancelled()
            if agent_cancellation_requested(self.connection, self.context.run_id):
                if self.state.get("action_mode") == "model":
                    return cancel_run(
                        self.connection, self.context.run_id, self.context.plan, context=self.context,
                        warning="Bounded Research Agent cancelled by user request.",
                        summary="cancelled: stopped at a tool boundary.",
                    )
                return cancel_run(self.connection, self.context.run_id, self.context.plan)
            elapsed = self.elapsed()
            if elapsed >= self.budgets.max_runtime_seconds:
                return self.stop("max_runtime_seconds budget reached")
            last = self.state.get("last_observation") or {}
            if last.get("status") == "fatal_error":
                return self.stop(f"fatal tool error in {last.get('tool')}")
            # A committed timeline resumes at publication, even on the final step.
            if (self.context.outputs.get("update_timeline") or {}).get("tool_result_status") == "success":
                return self.finalize()
            if int(self.state["steps_executed"]) >= self.budgets.max_steps:
                return self.stop("max_steps budget reached")
            outcome = strategy(self, elapsed)
            if outcome is not None:
                return outcome


def run_loop(
    run_id: str, execution: Any, durable_checkpoint: dict | None, *, registry_factory: Callable,
    clock: Callable[[], float], model: bool, strategy: Callable[[RunLoop, float], dict | None],
) -> dict:
    started = clock()
    with get_connection() as connection:
        run = fetch_agent_run_dict(connection, run_id)
        if run["status"] in TERMINAL_AGENT_RUN_STATUSES:
            return _terminal_outcome(connection, run)
        project = fetch_project_dict(connection, run["project_id"])
        ensure_real_project_for_agent(project)
        plan = parse_agent_plan(run["plan_json"])
        if not plan.get("user_confirmed"):
            reason = ("user confirmation is required before external or tool actions"
                      if model else "user confirmation required")
            return _stop_bounded_agent(
                connection, run, plan, _build_agent_context(connection, run, project, plan), _bounded_state(plan),
                execution=execution, reason=reason,
            )
        restore_bounded_checkpoint(plan, durable_checkpoint)
        state = _bounded_state(plan)
        context = _build_agent_context(connection, run, project, plan)
        registry = registry_factory(connection)
        steps = validate_workflow_plan(plan, registered_tools=registry.names())
        loop = RunLoop(
            connection, run, context, state, _agent_budgets(state), registry, execution,
            started, float(state["runtime_seconds_used"]), clock,
        )
        if model:
            state["action_mode"] = "model"
        else:
            state.setdefault("action_mode", "local")
        for step in steps:
            if step["status"] == "running":
                step["status"] = "queued"
        return loop.advance(strategy)
