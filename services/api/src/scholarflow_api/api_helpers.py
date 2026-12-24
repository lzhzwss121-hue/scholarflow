from __future__ import annotations

import hashlib
import json
import re

from fastapi import HTTPException

from scholarflow_api.abstract_translation import restore_abstract_presentation
from scholarflow_api.agent_core import ToolContext
from scholarflow_api.database import get_connection, new_id, row_to_dict
from scholarflow_api.full_text import normalize_persisted_evidence_qualification
from scholarflow_api.gap_identity import source_record_key
from scholarflow_api.rag_index import index_paper_abstract
from scholarflow_api.schemas import (
    BaselineMap,
    DirectionMemory,
    Paper,
    PaperCardCreateRequest,
    PaperMemoryHit,
    ResearchSight,
)

def ensure_project_exists(project_id: str) -> None:
    with get_connection() as connection:
        row = connection.execute(
            "SELECT id FROM projects WHERE id = ?",
            (project_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Project not found")


def fetch_project_dict(connection, project_id: str) -> dict:
    row = connection.execute(
        "SELECT * FROM projects WHERE id = ?",
        (project_id,),
    ).fetchone()
    project = row_to_dict(row)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def fetch_artifact_dict(connection, artifact_id: str | None) -> dict:
    if not artifact_id:
        raise HTTPException(status_code=500, detail="Agent did not create an artifact")
    row = connection.execute(
        "SELECT * FROM artifacts WHERE id = ?",
        (artifact_id,),
    ).fetchone()
    artifact = row_to_dict(row)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    return artifact


def fetch_paper_dict(connection, project_id: str, paper_id: str) -> dict:
    row = connection.execute(
        "SELECT * FROM papers WHERE id = ? AND project_id = ?",
        (paper_id, project_id),
    ).fetchone()
    paper = row_to_dict(row)
    if paper is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    return paper


def fetch_project_paper_dicts(connection, project_id: str) -> list[dict]:
    rows = connection.execute(
        """
        SELECT * FROM papers
        WHERE project_id = ?
        ORDER BY
            CASE priority WHEN 'High' THEN 0 WHEN 'Medium' THEN 1 ELSE 2 END,
            relevance_score DESC,
            year DESC
        """,
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_project_papers_by_ids(connection, project_id: str, paper_ids: list[str]) -> list[dict]:
    if not paper_ids:
        return []
    placeholders = ",".join("?" for _ in paper_ids)
    rows = connection.execute(
        f"""
        SELECT * FROM papers
        WHERE project_id = ? AND id IN ({placeholders})
        ORDER BY
            CASE priority WHEN 'High' THEN 0 WHEN 'Medium' THEN 1 ELSE 2 END,
            relevance_score DESC,
            year DESC
        """,
        (project_id, *paper_ids),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_project_paper_card_dicts(connection, project_id: str) -> list[dict]:
    rows = connection.execute(
        """
        SELECT
            pc.*,
            pc.rowid AS paper_card_rowid,
            p.title AS paper_title,
            p.authors AS paper_authors,
            p.abstract AS paper_abstract,
            p.year AS paper_year,
            p.type AS paper_type,
            p.venue AS paper_venue,
            p.source AS paper_source,
            p.url AS paper_url,
            p.pdf_url AS paper_pdf_url,
            p.relation AS paper_relation,
            p.priority AS paper_priority,
            p.code AS paper_code,
            p.relevance_score AS paper_relevance_score,
            p.relevance_quality AS paper_relevance_quality,
            p.matched_terms_json AS paper_matched_terms_json,
            p.review_required AS paper_review_required,
            a.title AS artifact_title,
            a.updated_at AS artifact_updated_at,
            a.content_json AS artifact_content_json
        FROM paper_cards pc
        LEFT JOIN papers p ON p.id = pc.paper_id
        LEFT JOIN artifacts a ON a.id = pc.artifact_id
        WHERE pc.project_id = ?
        ORDER BY pc.created_at DESC, pc.rowid DESC
        """,
        (project_id,),
    ).fetchall()
    enriched_rows = [enrich_paper_card_row(dict(row)) for row in rows]
    selected = select_best_paper_cards(enriched_rows)
    # Keep one active card for the UI and experiment selector. The gap audit
    # also needs earlier PDF observations, including versions no longer active.
    active = {card["paper_id"]: card for card in selected if card.get("paper_id")}
    for row in enriched_rows:
        current = active.get(row.get("paper_id"))
        if current and row is not current and row["evidence_level"] == "full_text":
            current.setdefault("gap_history", []).append(row)
    return selected


def enrich_paper_card_row(row: dict) -> dict:
    payload = parse_json_object(row.pop("artifact_content_json", "") or "")
    card_payload = payload.get("card") if isinstance(payload.get("card"), dict) else payload
    paper_payload = payload.get("paper") if isinstance(payload.get("paper"), dict) else {}
    row["gap_source"] = {
        name: paper_payload.get(name) for name in (
            "id", "source", "url", "pdf_url", "doi", "arxiv_id", "openalex_id", "paper_version",
        ) if paper_payload.get(name)
    }
    row["abstract_presentation"] = restore_abstract_presentation(
        card_payload.get("abstract_presentation"), paper_payload,
        paper_id=row.get("paper_id") or None, stored_abstract=row.get("paper_abstract"),
    )
    signals = card_payload.get("signals") if isinstance(card_payload.get("signals"), dict) else payload.get("signals")
    sections = card_payload.get("sections") if isinstance(card_payload.get("sections"), list) else payload.get("sections")
    if isinstance(signals, dict):
        row["signals"] = signals
        row["signals_json"] = json.dumps(signals, ensure_ascii=False)
    if isinstance(sections, list) and sections:
        row["sections_json"] = json.dumps(sections, ensure_ascii=False)
    full_text = payload.get("full_text") if isinstance(payload.get("full_text"), dict) else card_payload.get("full_text")
    row["full_text"] = full_text if isinstance(full_text, dict) else {}
    qualification_payload = (
        payload.get("evidence_qualification")
        if isinstance(payload.get("evidence_qualification"), dict)
        else card_payload.get("evidence_qualification")
    )
    qualification = normalize_persisted_evidence_qualification(
        qualification_payload,
        row["full_text"],
        has_abstract=bool(str(paper_payload.get("abstract") or "").strip()),
    )
    row["evidence_qualification"] = qualification.model_dump()
    row["evidence_level"] = qualification.level
    row["full_text"]["evidence_qualification"] = qualification.model_dump()
    row["artifact_id"] = row.get("artifact_id") or payload.get("artifact_id") or ""
    row["paper_title"] = row.get("paper_title") or paper_payload.get("title") or card_payload.get("paper_title") or ""
    row["updated_at"] = row.get("artifact_updated_at") or row.get("created_at") or ""
    return row


def select_best_paper_cards(rows: list[dict]) -> list[dict]:
    """Keep one evidence-best card per bound paper for downstream decisions.

    The artifacts remain append-only for auditability. This projection prevents
    an older or failed abstract-only card from downgrading a verified full-text
    card for the same paper_id.
    """
    selected: dict[str, dict] = {}
    unbound: list[dict] = []
    for row in rows:
        paper_id = str(row.get("paper_id") or "").strip()
        if not paper_id:
            unbound.append(row)
            continue
        current = selected.get(paper_id)
        if current is None or paper_card_sort_key(row) > paper_card_sort_key(current):
            selected[paper_id] = row
    combined = [*selected.values(), *unbound]
    return sorted(combined, key=paper_card_sort_key, reverse=True)


def paper_card_sort_key(row: dict) -> tuple[int, int, str, int]:
    qualification = (
        row.get("evidence_qualification")
        if isinstance(row.get("evidence_qualification"), dict)
        else {}
    )
    evidence_level = normalize_card_evidence_level(qualification.get("level"))
    verified_full_text = (
        evidence_level == "full_text"
        and qualification.get("verified") is True
    )
    evidence_rank = {
        "metadata_only": 0,
        "abstract_only": 1,
        "supplemental_text": 2,
        "full_text": 3,
    }.get(evidence_level, 0)
    return (
        evidence_rank,
        1 if verified_full_text else 0,
        str(row.get("created_at") or ""),
        int(row.get("paper_card_rowid") or 0),
    )


def parse_json_object(value: str) -> dict:
    try:
        parsed = json.loads(value or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def normalize_card_evidence_level(value) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    if normalized in {
        "metadata_only",
        "abstract_only",
        "supplemental_text",
        "full_text",
    }:
        return normalized
    return "metadata_only"


def fetch_read_paper_records(connection, project_id: str) -> list[dict]:
    rows = connection.execute(
        """
        SELECT DISTINCT p.*
        FROM paper_cards pc
        JOIN papers p ON p.id = pc.paper_id
        JOIN artifacts a ON a.id = pc.artifact_id
        WHERE pc.project_id = ? AND pc.paper_id IS NOT NULL
          AND (a.title LIKE 'direction_round_%_paper_card_%'
               OR a.title LIKE 'agent_direction_round_%_paper_card_%')
        ORDER BY pc.created_at ASC, pc.rowid ASC
        """,
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def to_paper_memory_hit(hit) -> PaperMemoryHit:
    memory = hit.memory
    serialized_hit = hit.to_dict()
    paper = Paper(
        id=memory.get("paper_id") or memory.get("id"),
        project_id=memory.get("project_id", ""),
        title=memory.get("title", ""),
        authors=memory.get("authors", ""),
        abstract="",
        year=memory.get("year", ""),
        type="memory",
        venue=memory.get("venue", ""),
        source=memory.get("source", ""),
        url=memory.get("url", ""),
        relation=memory.get("why_selected", ""),
        priority="High" if int(memory.get("self_read_priority") or 0) == 1 else "Medium",
        code="unknown",
        relevance_score=float(hit.score),
        created_at=memory.get("created_at", ""),
    )
    return PaperMemoryHit(
        paper=paper,
        direction=memory.get("direction", ""),
        round=int(memory.get("round_index") or 0),
        score=float(hit.score),
        title_score=float(getattr(hit, "title_score", 0.0)),
        keyword_score=float(getattr(hit, "keyword_score", 0.0)),
        section_score=float(getattr(hit, "section_score", 0.0)),
        priority_score=float(getattr(hit, "priority_score", 0.0)),
        snippets=hit.snippets,
        matched_query_terms=list(getattr(hit, "matched_query_terms", []) or []),
        query_coverage=float(getattr(hit, "query_coverage", 0.0)),
        evidence_quality=serialized_hit.get("evidence_quality", "metadata_only"),
        evidence_refs=serialized_hit.get("evidence_refs", []),
        abstract_translation=memory.get("abstract_translation", ""),
        weakest_assumption=memory.get("weakest_assumption", ""),
        minimal_reproduction=memory.get("minimal_reproduction", ""),
        counterexample=memory.get("counterexample", ""),
        follow_up_idea=memory.get("follow_up_idea", ""),
        why_selected=memory.get("why_selected", ""),
        research_sight=build_research_sight_response(memory.get("research_sight_json", "{}")),
        self_read_priority=bool(int(memory.get("self_read_priority") or 0)),
    )


def to_direction_memory_response(memory) -> DirectionMemory:
    baseline_map = memory.baseline_map if isinstance(memory.baseline_map, dict) else {}
    return DirectionMemory(
        direction=memory.direction,
        total_papers=memory.total_papers,
        round_count=memory.round_count,
        summary=memory.summary,
        paper_ids=memory.paper_ids,
        baseline_map=BaselineMap(**baseline_map) if baseline_map.get("direction") else None,
        updated_at=memory.updated_at,
    )


def build_research_sight_response(value: str) -> ResearchSight:
    try:
        parsed = json.loads(value or "{}")
    except json.JSONDecodeError:
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    defaults = {
        "motivation_sharpness": "",
        "solution_elegance": "",
        "evaluation_integrity": "",
        "paradigm_inspiration": "",
        "why_good": "",
        "why_not_good": "",
        "better_angle": "",
        "baseline_comparison": "",
        "next_step_proposal": "",
        "evidence_pack": {
            "evidence_level": "",
            "confidence": "",
            "snippets": [],
            "missing_evidence": [],
            "grounding_summary": "",
        },
        "critique_evidence": [],
    }
    for key, value in defaults.items():
        if key == "evidence_pack":
            if isinstance(parsed.get(key), dict):
                defaults[key] = parsed[key]
            continue
        if key == "critique_evidence":
            if isinstance(parsed.get(key), list):
                defaults[key] = parsed[key]
            continue
        defaults[key] = str(parsed.get(key, value))
    return ResearchSight(**defaults)


def build_paper_card_source(connection, project_id: str, payload: PaperCardCreateRequest) -> dict:
    if payload.paper_id:
        paper = fetch_paper_dict(connection, project_id, payload.paper_id)
        if payload.title:
            paper["title"] = payload.title
        if payload.abstract:
            paper["abstract"] = payload.abstract
        return paper

    title = payload.title.strip() or "User Provided Paper"
    if not payload.abstract and not payload.paper_text:
        raise HTTPException(status_code=400, detail="paper_id, abstract, or paper_text is required")
    return {
        "id": None,
        "project_id": project_id,
        "title": title,
        "authors": "user provided",
        "abstract": payload.abstract,
        "year": "",
        "type": "user_input",
        "venue": "pasted content",
        "source": "user",
        "url": "",
        "pdf_url": "",
        "relation": "用户提供内容生成的 Deep Paper Card。",
        "priority": "High",
        "code": "unknown",
        "relevance_score": 1.0,
        "relevance_quality": "strong",
        "matched_terms_json": "[]",
        "review_required": False,
        "created_at": "",
    }


def ensure_active_session(connection, project: dict, now: str) -> str:
    if project.get("active_session_id"):
        return project["active_session_id"]

    session_id = new_id("session")
    connection.execute(
        """
        INSERT INTO sessions (id, project_id, title, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (session_id, project["id"], "Agent Loop Session", "active", now, now),
    )
    connection.execute(
        "UPDATE projects SET active_session_id = ?, updated_at = ? WHERE id = ?",
        (session_id, now, project["id"]),
    )
    project["active_session_id"] = session_id
    return session_id


def insert_artifact_row(
    connection,
    project_id: str,
    title: str,
    kind: str,
    content_markdown: str,
    content_json: str,
    diff: str,
    now: str,
) -> dict:
    from scholarflow_api.jobs.context import current_job_id

    job_id = current_job_id()
    idempotency_key = (
        f"job:{job_id}:{kind}:{title}"
        if job_id
        else None
    )
    if idempotency_key:
        existing = connection.execute(
            "SELECT id FROM artifacts WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if existing is not None:
            connection.execute(
                """
                UPDATE artifacts
                SET project_id = ?, title = ?, kind = ?, content_markdown = ?,
                    content_json = ?, diff = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    project_id,
                    title,
                    kind,
                    content_markdown,
                    content_json,
                    diff,
                    now,
                    existing["id"],
                ),
            )
            connection.execute(
                "UPDATE projects SET updated_at = ? WHERE id = ?",
                (now, project_id),
            )
            artifact = connection.execute(
                "SELECT * FROM artifacts WHERE id = ?",
                (existing["id"],),
            ).fetchone()
            return dict(artifact)

    artifact_id = new_id("artifact")
    connection.execute(
        """
        INSERT INTO artifacts (
            id, project_id, title, kind, content_markdown, content_json,
            diff, created_at, updated_at, idempotency_key
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            artifact_id,
            project_id,
            title,
            kind,
            content_markdown,
            content_json,
            diff,
            now,
            now,
            idempotency_key,
        ),
    )
    connection.execute(
        "UPDATE projects SET updated_at = ? WHERE id = ?",
        (now, project_id),
    )
    artifact = connection.execute(
        "SELECT * FROM artifacts WHERE id = ?",
        (artifact_id,),
    ).fetchone()
    return dict(artifact)


def artifact_ref(artifact: dict) -> dict[str, str]:
    return {
        "id": str(artifact.get("id", "")),
        "title": str(artifact.get("title", "")),
        "kind": str(artifact.get("kind", "")),
        "created_at": str(artifact.get("created_at", "")),
    }


def output_summary(outputs: dict) -> dict[str, dict]:
    """Lossless for run decisions, without embedding entire papers or artifacts.

    Only observed tools are present. Summarizing a restored record a second
    time must preserve the same counts, warnings and source references.
    """
    fields = {
        "paper_count", "relevance_coverage", "errors", "warnings", "demo_mode",
        "round", "round_read_count", "total_read_count", "relevant_read_count",
        "review_status", "low_relevance_count", "off_topic_count", "recommended_paper_ids",
        "hit_count", "memory_hit_count", "raw_chunk_count", "total_memories",
        "answer_status", "reliability_status", "decision_status", "gap_count",
        "evidence_quality", "experiment_status", "anchor_paper_title", "experiment_claim",
        "independent_work_count", "conflicted_gap_group_count", "missing_execution_fields",
        "artifact_id", "artifact_ids", "artifact_count", "tool_result_status",
        "errors_count", "timeline_updated", "search_trace", "search_facts",
    }
    summary = {}
    for tool, data in outputs.items():
        if not isinstance(data, dict):
            continue
        record = {key: value for key, value in data.items() if key in fields}
        if isinstance(data.get("errors"), list):
            record["errors_count"] = len(data["errors"])
        if isinstance(data.get("artifacts"), list):
            record["artifact_ids"] = [
                item["id"] for item in data["artifacts"] if isinstance(item, dict) and item.get("id")
            ]
            record["artifact_count"] = len(record["artifact_ids"])
        summary[tool] = record
    return summary


def insert_paper_candidates(connection, project_id: str, papers: list, now: str) -> list[str]:
    if papers and not connection.in_transaction:
        # The version check and subsequent upsert must observe one writer order.
        connection.execute("BEGIN IMMEDIATE")
    paper_ids: list[str] = []
    for paper in papers:
        paper_id = build_paper_id(project_id, paper.source, paper.title)
        prior = connection.execute(
            "SELECT * FROM papers WHERE id = ? AND project_id = ?", (paper_id, project_id),
        ).fetchone()
        if prior:
            # Keep legacy foreign keys stable, including cards and indexed chunks.
            key = source_record_key(vars(paper))
            if source_record_key(dict(prior)) != key:
                paper_id = build_paper_id(project_id, paper.source, paper.title, record_key=key)
        paper_ids.append(paper_id)
        connection.execute(
            """
            INSERT INTO papers (
                id, project_id, title, authors, abstract, year, type, venue, source, url, pdf_url,
                doi, arxiv_id, openalex_id, canonical_work_id,
                relation, priority, code, relevance_score, relevance_quality, matched_terms_json,
                review_required, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                authors = excluded.authors,
                abstract = excluded.abstract,
                year = excluded.year,
                type = excluded.type,
                venue = excluded.venue,
                source = excluded.source,
                url = excluded.url,
                pdf_url = excluded.pdf_url,
                doi = excluded.doi,
                arxiv_id = excluded.arxiv_id,
                openalex_id = excluded.openalex_id,
                canonical_work_id = excluded.canonical_work_id,
                relation = excluded.relation,
                priority = excluded.priority,
                code = excluded.code,
                relevance_score = excluded.relevance_score,
                relevance_quality = excluded.relevance_quality,
                matched_terms_json = excluded.matched_terms_json,
                review_required = excluded.review_required
            """,
            (
                paper_id,
                project_id,
                paper.title,
                paper.authors,
                paper.abstract,
                paper.year,
                paper.type,
                paper.venue,
                paper.source,
                paper.url,
                getattr(paper, "pdf_url", ""),
                getattr(paper, "doi", ""),
                getattr(paper, "arxiv_id", ""),
                getattr(paper, "openalex_id", ""),
                getattr(paper, "canonical_work_id", ""),
                paper.relation,
                paper.priority,
                paper.code,
                paper.relevance_score,
                getattr(paper, "relevance_quality", "medium"),
                json.dumps(getattr(paper, "matched_terms", []) or [], ensure_ascii=False),
                1 if getattr(paper, "review_required", False) else 0,
                now,
            ),
        )
        abstract = str(paper.abstract or "").strip()
        if abstract:
            index_paper_abstract(
                connection,
                project_id=project_id,
                paper_id=paper_id,
                abstract=abstract,
                source_origin=str(paper.source or ""),
                now=now,
            )
    return paper_ids


def build_paper_id(project_id: str, source: str, title: str, *, record_key: str = "") -> str:
    identity = f"{project_id}:{source}:{title.lower()}"
    if record_key:
        identity += f":record:{record_key}"
    digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:16]
    return f"paper_{digest}"

def infer_agent_direction(context: ToolContext) -> str:
    """Stable local memory key, never a literature request or model-supplied query."""
    candidates = [
        context.project.get("keyword", ""),
        context.project.get("field", ""),
        context.project.get("title", ""),
    ]
    for value in candidates:
        normalized = " ".join(str(value or "").split())
        if normalized:
            return normalized[:500]
    return "AI research reliability"


def next_agent_direction_round(connection, project_id: str) -> int:
    rows = connection.execute(
        """
        SELECT title FROM artifacts
        WHERE project_id = ?
          AND (title LIKE 'direction_review_round_%' OR title LIKE 'agent_direction_review_round_%')
        """,
        (project_id,),
    ).fetchall()
    rounds: list[int] = []
    for row in rows:
        title = dict(row).get("title", "")
        match = re.search(r"round_(\d+)", title)
        if match:
            rounds.append(int(match.group(1)))
    return min(max(rounds or [0]) + 1, 3)


def mark_plan_step(plan: dict, tool_name: str, status: str) -> None:
    for step in plan["steps"]:
        if step["tool"] == tool_name:
            step["status"] = status


def mark_plan_step_by_id(plan: dict, step_id: str, status: str, metrics: dict[str, object] | None = None) -> None:
    for step in plan["steps"]:
        if step.get("id") == step_id:
            step["status"] = status
            if metrics is not None:
                step["metrics"] = metrics
            return


def infer_tool_summary_metrics(data: dict | None) -> dict[str, object]:
    data = data or {}
    metrics: dict[str, object] = {}
    if "paper_count" in data:
        metrics["paper_count"] = int(data.get("paper_count") or 0)
    if "artifacts" in data and isinstance(data.get("artifacts"), list):
        metrics["artifact_count"] = len(data["artifacts"])
    elif data.get("artifact") or data.get("artifact_id"):
        metrics["artifact_count"] = 1
    warning_messages = [
        *[str(item) for item in data.get("warnings", []) or []],
        *[str(item) for item in data.get("errors", []) or []],
    ]
    metrics.update(build_warning_summary_metrics(warning_messages))
    if "hit_count" in data:
        metrics["memory_hit_count"] = int(data.get("hit_count") or 0)
    if "experiment_status" in data:
        metrics["experiment_status"] = str(data.get("experiment_status") or "")
    if "review_status" in data:
        metrics["review_status"] = str(data.get("review_status") or "")
    if "total_read_count" in data:
        metrics["total_read_count"] = int(data.get("total_read_count") or 0)
    if "artifact_id" in data:
        metrics["artifact_id"] = str(data.get("artifact_id") or "")
    return metrics


def build_warning_summary_metrics(messages: list[str]) -> dict[str, object]:
    raw = [re.sub(r"\s+", " ", str(message or "")).strip() for message in messages]
    raw = [message for message in raw if message]
    unique = list(dict.fromkeys(raw))
    groups: dict[str, dict[str, object]] = {}
    for message in raw:
        code = warning_group_code(message)
        group = groups.setdefault(code, {"code": code, "count": 0, "examples": []})
        group["count"] = int(group["count"]) + 1
        examples = group["examples"]
        if isinstance(examples, list) and message not in examples and len(examples) < 3:
            examples.append(message)
    return {
        # Keep the legacy field as the unique user-visible count.
        "warning_count": len(unique),
        "warning_count_raw": len(raw),
        "warning_count_unique": len(unique),
        "warning_groups": list(groups.values()),
    }


def warning_group_code(message: str) -> str:
    lower = message.lower()
    http_status = re.search(r"\b(?:http\s*)?([45]\d{2})\b", lower)
    if http_status:
        return f"http_{http_status.group(1)}"
    known_groups = [
        ("timeout", ("timeout", "timed out", "超时")),
        ("off_topic_filtered", ("off-topic", "off topic", "离题")),
        ("weak_relevance_filtered", ("weak relevance", "weak_match", "弱相关")),
        ("pdf_unavailable", ("pdf", "full text", "全文")),
        ("rate_limited", ("rate limit", "限流")),
    ]
    for code, markers in known_groups:
        if any(marker in lower for marker in markers):
            return code
    prefix = re.match(r"([a-z][a-z0-9_.-]{2,40})(?:\s*[:：]|_)", lower)
    if prefix:
        return prefix.group(1).replace(".", "_").replace("-", "_")
    return "other"


def infer_agent_paper_count(plan: dict, papers: list[dict]) -> int:
    if papers:
        return len(papers)
    for step in plan.get("steps", []):
        metrics = step.get("metrics") if isinstance(step, dict) else None
        if isinstance(metrics, dict) and int(metrics.get("paper_count") or 0) > 0:
            return int(metrics["paper_count"])
    return 0


def collect_agent_summary_metrics(plan: dict, paper_count: int) -> dict[str, object]:
    summary: dict[str, object] = {
        "paper_count": paper_count,
        "artifact_count": 0,
        "warning_count": 0,
    }
    for step in plan.get("steps", []):
        metrics = step.get("metrics") if isinstance(step, dict) else None
        if not isinstance(metrics, dict):
            continue
        tool = str(step.get("tool", ""))
        if tool:
            summary[f"{tool}_metrics"] = metrics
        summary["artifact_count"] = int(summary["artifact_count"]) + int(metrics.get("artifact_count") or 0)
        summary["warning_count"] = int(summary["warning_count"]) + int(metrics.get("warning_count") or 0)
        if tool == "literature_search" and int(metrics.get("paper_count") or 0) > 0:
            summary["paper_count"] = int(metrics["paper_count"])
        if tool == "research_memory_query" and "memory_hit_count" in metrics:
            summary["memory_hit_count"] = int(metrics.get("memory_hit_count") or 0)
        if tool == "research_decision" and metrics.get("experiment_status"):
            summary["experiment_status"] = str(metrics["experiment_status"])
        if tool == "direction_review" and metrics.get("review_status"):
            summary["review_status"] = str(metrics["review_status"])
    return summary
