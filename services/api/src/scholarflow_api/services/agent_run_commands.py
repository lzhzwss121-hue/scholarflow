"""API commands: enqueue with confirmation, request cancellation, read verified snapshots."""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from scholarflow_api.api_helpers import fetch_project_dict
from scholarflow_api.database import get_connection, utc_now
from scholarflow_api.jobs.repository import cancel_job, enqueue_job
from scholarflow_api.repositories.agent_run_repository import (
    mark_agent_run_running, request_agent_cancellation, update_agent_plan,
)
from scholarflow_api.repositories.tool_event_repository import insert_tool_event
from scholarflow_api.schemas import AgentExecuteRequest, AgentExecuteResponse, AgentRunStatusResponse
from scholarflow_api.services.agent_plan_service import ensure_real_project_for_agent
from scholarflow_api.services.agent_report_service import resolve_report
from scholarflow_api.services.agent_run_progress import fetch_agent_run_dict, persist_agent_run_progress
from scholarflow_api.services.agent_run_projection import (
    TERMINAL_AGENT_RUN_STATUSES, execute_response_from_status, project_run_status,
)
from scholarflow_api.services.agent_run_state import _intermediate_refs, parse_agent_plan
from scholarflow_api.services.agent_run_terminal import cancel_run, persist_agent_job_cancellation
from scholarflow_api.services.workflow_response import unique_strings


def agent_status_response_from_run(connection: Any, run_dict: dict) -> AgentRunStatusResponse:
    plan = parse_agent_plan(run_dict.get("plan_json", "{}"))
    status, artifact = resolve_report(connection, run_dict, plan)
    return project_run_status(
        run_dict, plan, report_status=status, artifact_dict=artifact,
        artifact_refs_payload=_intermediate_refs(connection, run_dict, plan),
    )


def get_agent_run_status(run_id: str) -> AgentRunStatusResponse:
    with get_connection() as connection:
        run_dict = fetch_agent_run_dict(connection, run_id)
        return agent_status_response_from_run(
            connection,
            run_dict,
        )


def cancel_agent_run(run_id: str) -> AgentRunStatusResponse:
    cancelled_at = utc_now()
    should_cancel_job = False
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        run_dict = fetch_agent_run_dict(connection, run_id)
        plan = parse_agent_plan(run_dict["plan_json"])
        status = str(run_dict["status"])
        if status in TERMINAL_AGENT_RUN_STATUSES:
            return agent_status_response_from_run(
                connection,
                run_dict,
            )
        if status == "planned":
            cancel_run(
                connection, run_id, plan, warning="Bounded Research Agent run cancelled before execution.",
                summary="cancelled: stopped before execution.",
            )
        else:
            should_cancel_job = True
            request_agent_cancellation(
                connection,
                run_id=run_id,
                requested_at=cancelled_at,
            )
            plan["warnings"] = unique_strings(
                [
                    *(plan.get("warnings", []) or []),
                    (
                        "Cancellation requested; current tool "
                        "will finish before stopping."
                    ),
                ]
            )
            plan["run_status_summary"] = (
                "running: cancellation requested; "
                "waiting for current tool to finish."
            )
            plan["updated_at"] = cancelled_at
            update_agent_plan(
                connection,
                run_id=run_id,
                plan=plan,
                updated_at=cancelled_at,
            )
        insert_tool_event(
            connection,
            run_dict["session_id"],
            "agent.cancel",
            "running" if status == "running" else "cancelled",
            (
                "已请求取消 Bounded Research Agent run；"
                "当前 tool 结束后会停止后续步骤。"
                if status == "running"
                else "已取消尚未开始执行的 Bounded Research Agent run。"
            ),
            cancelled_at,
        )
    if should_cancel_job:
        cancelled_job = cancel_job(run_id)
        if (
            cancelled_job is not None
            and cancelled_job.status == "cancelled"
        ):
            persist_agent_job_cancellation(cancelled_job)
    return get_agent_run_status(run_id)


def execute_agent_run(
    run_id: str,
    payload: AgentExecuteRequest,
) -> AgentExecuteResponse:
    if not payload.confirmed:
        raise HTTPException(
            status_code=400,
            detail=(
                "Bounded Research Agent run execution "
                "requires confirmation"
            ),
        )

    now = utc_now()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        run_dict = fetch_agent_run_dict(connection, run_id)
        project = fetch_project_dict(
            connection,
            run_dict["project_id"],
        )
        ensure_real_project_for_agent(project)
        if str(run_dict["status"]) in {
            "running",
            *TERMINAL_AGENT_RUN_STATUSES,
        }:
            return execute_response_from_status(
                agent_status_response_from_run(
                    connection,
                    run_dict,
                )
            )

        plan = parse_agent_plan(run_dict["plan_json"])
        plan["user_confirmed"] = True
        mark_agent_run_running(
            connection,
            run_id=run_id,
            started_at=now,
        )
        insert_tool_event(
            connection,
            run_dict["session_id"],
            "agent.execute",
            "running",
            (
                "Bounded Research Agent 已启动；前端将通过轮询刷新 "
                "tool timeline、artifact 和 workflow steps。"
            ),
            now,
        )
        persist_agent_run_progress(
            connection,
            run_id,
            plan,
            "running",
            commit=False,
        )
        enqueue_job(
            job_id=run_id,
            project_id=str(run_dict["project_id"]),
            session_id=str(run_dict["session_id"]),
            job_type="agent_run",
            payload={"run_id": run_id},
            dedupe_key=f"agent_run:{run_id}",
            connection=connection,
        )

    return execute_response_from_status(get_agent_run_status(run_id))
