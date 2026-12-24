"""Provenance checks and atomic promotion of an Agent report draft."""

from __future__ import annotations

import json
from typing import Any

from scholarflow_api.agent_core import BOUNDED_AGENT_LABEL, ToolContext, render_execution_markdown


REPORT_FIELDS = (
    "execution_mode", "bounded_agent", "summary_metrics", "run_status_summary",
    "warnings", "workflow_steps", "artifact_refs", "tool_outputs", "paper_count",
    "report_status", "result_artifact_id", "completed_at",
)


def report_row(connection: Any, run: dict, artifact_id: str | None, role: str) -> dict | None:
    """Names, list order and a project match alone do not prove run ownership."""
    if not artifact_id:
        return None
    row = connection.execute(
        "SELECT * FROM artifacts WHERE id = ? AND project_id = ?",
        (artifact_id, run["project_id"]),
    ).fetchone()
    if row is None:
        return None
    try:
        payload = json.loads(row["content_json"] or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or any((
        payload.get("run_id") != run["id"],
        payload.get("project_id") != run["project_id"],
        payload.get("producer") != "save_artifact",
        payload.get("artifact_role") != role,
    )):
        return None
    if role == "final_report" and (
        payload.get("status") != run["status"] or payload.get("result_artifact_id") != artifact_id
    ):
        return None
    return dict(row)


def saved_report_id(plan: dict) -> str | None:
    outputs = plan.get("tool_outputs")
    saved = outputs.get("save_artifact") if isinstance(outputs, dict) else None
    if not isinstance(saved, dict) or saved.get("tool_result_status") != "success":
        return None
    for step in plan.get("steps", []):
        if step.get("tool") == "save_artifact" and step.get("status") == "done":
            metrics = step.get("metrics") or {}
            if (metrics.get("tool_result_status") == "success"
                    and metrics.get("artifact_id") == saved.get("artifact_id")):
                return saved.get("artifact_id") or None
    return None


def resolve_report(connection: Any, run: dict, plan: dict) -> tuple[str, dict | None]:
    """Do not silently promote ambiguous or malformed historical artifacts."""
    status = plan.get("report_status")
    if plan.get("run_id") != run["id"] or plan.get("project_id") != run["project_id"]:
        return "unknown", None
    saved = saved_report_id(plan)
    result_id = run.get("result_artifact_id")
    if result_id:
        if (status == "final" and saved == result_id and plan.get("result_artifact_id") == result_id
                and run["status"] in {"completed", "completed_with_warnings", "partial"}):
            row = report_row(connection, run, saved, "final_report")
            if row:
                payload = json.loads(row["content_json"])
                if payload.get("plan") == plan and all(
                    key in plan and payload.get(key) == plan[key] for key in REPORT_FIELDS
                ):
                    return "final", row
        return "unknown", None
    if status == "draft" and report_row(connection, run, saved, "report_draft"):
        return "draft", None
    return ("missing" if status == "missing" else "unknown"), None


def publish_report(connection: Any, draft: dict, context: ToolContext, status: str) -> None:
    """Called inside the same transaction as the terminal plan and timeline."""
    plan = context.plan
    payload = json.loads(draft["content_json"])
    payload.update(
        artifact_role="final_report",
        agent_label=BOUNDED_AGENT_LABEL,
        status=status,
        task=context.task,
        plan=plan,
        **{key: plan[key] for key in REPORT_FIELDS},
    )
    markdown = render_execution_markdown(
        context.task, context.project, plan, context.papers, plan["tool_outputs"], context.artifacts,
    )
    cursor = connection.execute(
        """UPDATE artifacts SET content_markdown = ?, content_json = ?, diff = ?, updated_at = ?
           WHERE id = ? AND project_id = ? AND content_json = ?""",
        (markdown, json.dumps(payload, ensure_ascii=False, indent=2),
         f"+ Final Agent report: {status}", plan["updated_at"],
         draft["id"], context.project["id"], draft["content_json"]),
    )
    if cursor.rowcount != 1:
        raise RuntimeError("Agent report draft changed during publication")
