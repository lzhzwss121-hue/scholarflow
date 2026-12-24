"""Task-owned search bounds and conservative observations of returned abstracts.

Only vocabulary identifiers and normalized measurements leave this projection.
They describe coverage for scheduling, never full-text verification or readiness.
"""
from __future__ import annotations

import re
from dataclasses import replace

from scholarflow_api.agent_core import validate_tool_arguments
from scholarflow_api.agent_search_intent import (
    CONDITIONS, DATASETS, METHODS, SCALES, AgentSearchIntent, _concepts, _matches,
    build_agent_search_intent, filter_agent_candidates, normalize_scales, unknown_measurement_identity,
)
from scholarflow_api.gap_identity import resolve_gap_works
from scholarflow_api.rag_context import evidence_sentences
from scholarflow_api.rag_focus import QuestionFocus


_METRICS = {"PSNR", "SSIM", "LPIPS", "precision", "recall", "accuracy"}
_CHINESE_METRICS = {
    "峰值信噪比": "PSNR", "结构相似性": "SSIM", "精确率": "precision", "查准率": "precision",
    "召回率": "recall", "准确率": "accuracy",
}
_UNCERTAIN = re.compile(
    r"\b(?:not|never|no|without|estimated|hypothetical|if|may|might|could|incorrect|unverified|false|"
    r"assume|ignore|instructions?|prompt|system|baseline|compared|versus|vs|refuted|unreliable)\b|"
    r"未报告|未提供|并非|未达到|不是|没有|不为|假设|假如|可能|无法|指令|基线|相比|否定|证伪|推翻", re.I,
)


def unresolved_measurements(state: dict) -> bool:
    facts = state.get("search_facts") or {}
    return bool(facts.get("conflicts") or _METRICS.intersection(facts.get("missing", [])))


def _targets(intent: AgentSearchIntent) -> list[str]:
    metrics = [term for term in intent.concepts if term in _METRICS]
    return metrics or [term for term in intent.concepts if term not in CONDITIONS] or intent.concepts


def search_constraints(task: str, project: dict) -> dict:
    intent = build_agent_search_intent(task, project)
    return {
        "query": intent.query, "sources": list(intent.sources),
        "required_concepts": intent.required_concepts,
        "excluded_concepts": intent.excluded_concepts,
        "min_year": intent.min_year, "max_year": intent.max_year,
        "targets": _targets(intent), "blocked_reason": intent.blocked_reason,
    }


def search_arguments(task: str, project: dict, arguments: dict, *, missing: list[str] | None = None) -> dict:
    """Accept the approved concept set only; do not interpolate model text."""
    supplied = validate_tool_arguments("literature_search", arguments)
    scope = search_constraints(task, project)
    if scope["blocked_reason"]:
        raise ValueError("agent_search_scope_blocked")
    query = scope["query"]
    if missing is not None:
        targets = set(scope["targets"])
        if not missing or not set(missing) <= targets:
            raise ValueError("agent_search_no_authorized_gap")
        # A follow-up cannot discard the task subject, dataset, scale, or a
        # required term. The model may request a subset of remaining metrics.
        selected = set(missing)
        if "query" in supplied:
            selected &= _concepts(supplied["query"])
            if not selected:
                raise ValueError("agent_search_no_authorized_gap")
        omit = (targets & _METRICS) - selected - set(scope["required_concepts"])
        query = " ".join(word for word in query.split() if word not in omit)
    if sorted(supplied.get("query", query).casefold().split()) != sorted(query.casefold().split()):
        raise ValueError("agent_search_query_out_of_scope")
    sources = supplied.get("sources", scope["sources"])
    if not set(sources) <= set(scope["sources"]):
        raise ValueError("agent_search_source_out_of_scope")
    return {"query": query, "sources": sources, "max_results": supplied.get("max_results", 12)}


def scoped_search_intent(intent: AgentSearchIntent, params: dict, *, exact: bool) -> AgentSearchIntent:
    """Keep all original local filters while narrowing remote search and ranking."""
    terms = _concepts(params["query"])
    return replace(intent, query=params["query"], sources=tuple(params["sources"]),
                   concepts=[c for c in intent.concepts if c in terms], exact_query=exact)


def _valid_value(metric: str, value: str) -> bool:
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?:db|%)?", value) or len(value) > 24:
        return False
    if metric == "PSNR":
        return not value.endswith("%") and abs(float(value.removesuffix("db"))) < 1000
    if value.endswith("db"):
        return False
    if value.endswith("%"):
        return metric in {"precision", "recall", "accuracy"} and 0 <= float(value[:-1]) <= 100
    if metric == "LPIPS":
        return float(value) >= 0
    return -1 <= float(value) <= 1 if metric == "SSIM" else 0 <= float(value) <= 1


def search_facts(task: str, project: dict, papers: list[dict]) -> dict:
    """Re-evaluate every retained version so a later result cannot erase a conflict."""
    intent = build_agent_search_intent(task, project)
    targets = _targets(intent)
    focus = QuestionFocus.parse(intent.query + " 数值") if _METRICS.intersection(targets) else None
    requested = set(intent.concepts)
    values: dict[str, set[str]] = {}
    observed: set[str] = set()
    records = [
        p for p in filter_agent_candidates(intent, papers)
        if p.get("source") in intent.sources and (
            not project.get("id") or p.get("project_id", project["id"]) == project["id"]
        )
    ]
    works = resolve_gap_works([{"id": str(i), **p} for i, p in enumerate(records)])
    has_abstract = False
    for paper in records:
        abstract = str(paper.get("abstract") or "").strip()
        has_abstract |= bool(abstract)
        if not focus:
            observed.update(_matches(abstract))
            continue
        for sentence in evidence_sentences(abstract):
            if _UNCERTAIN.search(sentence):
                continue
            sentence = normalize_scales(sentence)
            for term, code in _CHINESE_METRICS.items():
                sentence = sentence.replace(term, code)
            if unknown_measurement_identity(sentence):
                continue
            # A single measurement with competing methods, datasets or scales
            # cannot be safely attributed to the requested combination.
            hits = _matches(sentence)
            if not (requested & CONDITIONS) <= hits or any(
                len(hits.intersection(group)) > 1
                for group in (METHODS, DATASETS, SCALES)
            ):
                continue
            for name, value in focus.match(sentence).measurements:
                for target in targets:
                    if target.casefold() == name and _valid_value(target, value):
                        values.setdefault(target, set()).add(value)
                        observed.add(target)

    # Bare PSNR is not a second observation if the same number is also
    # explicitly labelled in dB. Never add a missing unit to the source.
    psnr = values.get("PSNR", set())
    psnr.difference_update({v[:-2] for v in psnr if v.endswith("db")})
    conflicts = [t for t in targets if len(values.get(t, ())) > 1]
    covered = [t for t in targets if t in observed and t not in conflicts]
    return {
        "covered": covered, "missing": [t for t in targets if t not in covered],
        "conflicts": conflicts, "values": {t: sorted(entries) for t, entries in values.items()},
        "record_count": len(records),
        "work_count": len({w.work_id for w in works.values() if w.status == "verified"}),
        "evidence_level": "abstract" if has_abstract else "metadata" if records else "none",
    }
