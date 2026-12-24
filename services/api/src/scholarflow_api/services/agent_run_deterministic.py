"""Local order and provider fallback: no additional model calls."""
from __future__ import annotations

from scholarflow_api.agent_core import AgentActionDecision
from scholarflow_api.services.agent_run_loop import RunLoop
from scholarflow_api.services.agent_run_state import _agent_observation


def deterministic_step(loop: RunLoop, elapsed: float) -> dict | None:
    state, context = loop.state, loop.context
    if state.get("retry_parent"):
        if loop.revisions_exhausted():
            return loop.stop("max_plan_revisions budget reached")
        loop.revise("local_retry", None, _agent_observation(state, context), elapsed)
    eligible = loop.eligible()
    if not eligible:
        return loop.finalize()
    decision = AgentActionDecision("tool", eligible[0], reasoning_summary="deterministic tool order")
    result = loop.run_tool(decision, _agent_observation(state, context))
    if result.status == "retryable_error" and loop.execution is not None:
        # The committed failed observation survives a durable retry.
        raise RuntimeError(result.summary)
    if result.status in {"retryable_error", "fatal_error"}:
        return loop.stop(f"{result.tool}: {result.status}: {result.summary}")
    return None
