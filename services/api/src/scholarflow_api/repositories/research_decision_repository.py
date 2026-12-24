from __future__ import annotations

import sqlite3

from pydantic import ValidationError

from scholarflow_api.schemas import ExecutionConditions


def load_execution_conditions(connection: sqlite3.Connection, project_id: str) -> ExecutionConditions:
    row = connection.execute(
        """SELECT e.anchor_paper_id, e.conditions_json FROM project_execution_conditions e
           JOIN papers p ON p.id = e.anchor_paper_id AND p.project_id = e.project_id
           WHERE e.project_id = ?""",
        (project_id,),
    ).fetchone()
    if row:
        try:
            record = ExecutionConditions.model_validate_json(row["conditions_json"])
        except ValidationError:
            return ExecutionConditions()
        if record.anchor_paper_id == row["anchor_paper_id"]:
            return record
    return ExecutionConditions()


def replace_execution_conditions(
    connection: sqlite3.Connection, project_id: str, record: ExecutionConditions, now: str,
) -> None:
    # Full replacement: a revoked permission must not survive a partial edit.
    if not record.anchor_paper_id:
        connection.execute("DELETE FROM project_execution_conditions WHERE project_id = ?", (project_id,))
        return
    connection.execute(
        """INSERT INTO project_execution_conditions
           (project_id, anchor_paper_id, conditions_json, updated_at)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(project_id) DO UPDATE SET
               anchor_paper_id=excluded.anchor_paper_id,
               conditions_json=excluded.conditions_json, updated_at=excluded.updated_at""",
        (project_id, record.anchor_paper_id, record.model_dump_json(exclude_defaults=True), now),
    )


def update_project_stage(
    connection: sqlite3.Connection,
    project_id: str,
    stage: str,
    updated_at: str,
) -> None:
    connection.execute(
        "UPDATE projects SET stage = ?, updated_at = ? WHERE id = ?",
        (stage, updated_at, project_id),
    )
