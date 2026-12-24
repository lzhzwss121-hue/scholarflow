"""Public Agent API and dependency injection seam. Route to one strategy, at most one fallback."""
from __future__ import annotations

from functools import partial
import time
from typing import Any

from scholarflow_api.agent_core import get_model_provider
from scholarflow_api.database import get_connection
from scholarflow_api.jobs.models import DurableJob, LeaseLost
from scholarflow_api.services.agent_run_bounded import bounded_step
from scholarflow_api.services.agent_run_commands import (
    agent_status_response_from_run, cancel_agent_run, execute_agent_run, get_agent_run_status,
)
from scholarflow_api.services.agent_run_deterministic import deterministic_step
from scholarflow_api.services.agent_run_loop import run_loop
from scholarflow_api.services.agent_run_progress import fetch_agent_run_dict, persist_agent_run_progress
from scholarflow_api.services.agent_run_projection import (
    TERMINAL_AGENT_RUN_STATUSES, agent_run_summary, agent_workflow_steps, current_agent_tool,
    execute_response_from_status, serialize_artifact_refs, serialize_workflow_steps,
)
from scholarflow_api.services.agent_run_state import (
    _apply_tool_result, _bounded_state, _restored_tool_outputs, _step_for_tool,
    parse_agent_plan, restore_bounded_checkpoint,
)
from scholarflow_api.services.agent_run_terminal import (
    _terminal_outcome, mark_queued_agent_steps_cancelled, persist_agent_job_cancellation,
    persist_agent_job_failure, record_failure,
)
from scholarflow_api.services.agent_tool_service import build_agent_tool_registry
from scholarflow_api.services.workflow_response import (
    direction_step_status, literature_step_status, make_artifact_refs,
    memory_step_status, unique_strings, workflow_step_state,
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
        if not outcome.get("fallback"):
            return outcome
        # The committed fallback supersedes the worker's original model checkpoint.
        durable_checkpoint = None
    if registry_factory is None and not durable_checkpoint:
        return run_deterministic_agent_loop(run_id, execution=execution)
    return run_deterministic_agent_loop(
        run_id,
        execution=execution,
        durable_checkpoint=durable_checkpoint,
        registry_factory=registry_factory,
    )


def run_bounded_agent_loop(
    run_id: str,
    execution: Any = None,
    durable_checkpoint: dict[str, Any] | None = None,
    *,
    registry_factory: Any = None,
    provider_factory: Any = None,
) -> dict[str, Any]:
    return run_loop(
        run_id, execution, durable_checkpoint, registry_factory=registry_factory or build_agent_tool_registry,
        clock=time.monotonic, model=True,
        strategy=partial(bounded_step, provider_factory=provider_factory or get_model_provider),
    )


def run_deterministic_agent_loop(
    run_id: str,
    execution: Any = None,
    *,
    registry_factory: Any = None,
    durable_checkpoint: dict[str, Any] | None = None,
) -> dict:
    return run_loop(
        run_id, execution, durable_checkpoint, registry_factory=registry_factory or build_agent_tool_registry,
        clock=time.monotonic, model=False, strategy=deterministic_step,
    )


def run_agent_job(
    job: DurableJob,
    execution: Any,
) -> dict:
    return run_agent_loop(
        job.id,
        execution=execution,
        durable_checkpoint=job.checkpoint,
    )


def run_agent_loop_background(run_id: str) -> None:
    try:
        run_agent_loop(run_id)
    except Exception as error:  # noqa: BLE001
        try:
            record_failure(run_id, error)
        except Exception:
            return
