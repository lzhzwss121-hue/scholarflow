"""Server-owned search attempts and compact observations for the bounded loop."""
from __future__ import annotations

from scholarflow_api.agent_core import ToolContext, ToolResult
from scholarflow_api.agent_search_scope import search_arguments, search_constraints, search_facts
from scholarflow_api.schemas import AgentBudgetUsage


SEARCH = "literature_search"


def _fingerprint(query: str) -> tuple[str, ...]:
    # Task vocabulary is canonicalized by search_arguments, order is immaterial.
    return tuple(sorted(set(query.casefold().split())))


def next_search(context: ToolContext, state: dict) -> tuple[dict, str]:
    """Grant no authority here. Offer only an immediately actionable, narrower query."""
    history = state.get("search_history") or []
    if not history:
        return {}, ""
    last = history[-1]
    if last["status"] in {"fatal_error", "retryable_error"}:
        return {}, "来源失败，不能据此判断证据是否缺失"
    if not last["query"]:
        return {}, "无法安全提取检索主题"
    if last["conflicts"]:
        return {}, "发现冲突，保留分歧并停止自动补检"
    if not last["missing"]:
        return {}, "已覆盖请求项，无需补检"
    if not last["gained"]:
        return {}, "未增加可用证据，停止补检"
    if context.plan.get("execution_mode") != "bounded_observe_reason_act":
        return {}, "固定流程不自主补检"
    if (state.get("last_observation") or {}).get("tool") != SEARCH or context.artifact_id:
        return {}, "已进入后续步骤"
    if state["plan_revision_count"] >= state["budgets"].get("max_replans", 0):
        return {}, "已达到修订预算"
    if state["steps_executed"] >= state["budgets"]["max_steps"]:
        return {}, "已达到工具步数预算"
    try:
        args = search_arguments(context.task, context.project, {
            "sources": last["sources"], "max_results": last["max_results"],
        }, missing=last["missing"])
    except ValueError:
        return {}, "没有满足约束的补检式"
    used = {_fingerprint(q) for q in state.get("searched_queries", [])}
    if _fingerprint(args["query"]) in used:
        return {}, "规范化检索式重复，停止补检"
    return args, ""


def scoped_arguments(context: ToolContext, state: dict, supplied: dict, step: dict | None) -> dict:
    """Validate against the original task and the most recent narrower authorization."""
    if step and not step.get("attempt_of") and not supplied:
        return {}  # Legacy empty arguments keep the original expansion policy.
    history = state.get("search_history") or []
    if not step:
        suggested, _ = next_search(context, state)
        if not suggested:
            raise ValueError("no_authorized_search")
        missing = history[-1]["missing"]
    else:
        missing = step.get("missing_targets")
        if step.get("kind") == "retry" and not supplied:
            return dict(step.get("arguments") or {})
    arguments = dict(supplied)
    if history:
        last = history[-1]
        if (not set(arguments.setdefault("sources", last["sources"])) <= set(last["sources"])
                or arguments.setdefault("max_results", last["max_results"]) > last["max_results"]):
            raise ValueError("search_scope_widened")
    args = search_arguments(context.task, context.project, arguments, missing=missing)
    if not step and _fingerprint(args["query"]) in {_fingerprint(q) for q in state["searched_queries"]}:
        raise ValueError("duplicate_search")
    return args


def authorize_attempt(plan: dict, parent: dict, kind: str, arguments: dict) -> dict:
    """Mint a distinct slot before the normal revision validator sees the remaining plan."""
    state = plan["bounded_agent"]
    number = state["plan_revision_count"] + 1
    if (number > state["budgets"]["max_replans"] or state["steps_executed"] >= state["budgets"]["max_steps"]
            or parent["status"] in {"running", "queued"}):
        raise ValueError("attempt_not_authorized")
    tool = parent["tool"]
    retry = kind == "retry"
    if retry:
        if parent["metrics"]["tool_result_status"] != "retryable_error":
            raise ValueError("not_retryable")
    elif tool != SEARCH or kind != "supplement":
        raise ValueError("not_a_search_gap")
    attempt = {
        "id": f"{tool}:{kind}:{number}", "attempt_of": parent["id"], "tool": tool,
        "title": ("重试 · " if retry else "补检 · ") + parent["title"].split(" · ")[-1],
        "detail": "暂时性错误后重试" if retry else "仅补检尚未覆盖的任务指标",
        "kind": kind, "arguments": arguments, "status": "queued", "metrics": {},
        "missing_targets": parent.get("missing_targets") if retry else state["search_history"][-1]["missing"],
    }
    if any(s["id"] == attempt["id"] or (s["tool"] == tool and s["status"] == "queued")
           for s in plan["steps"]):
        raise ValueError("duplicate_attempt")
    if retry:
        plan["steps"].insert(plan["steps"].index(parent) + 1, attempt)
    else:
        plan["steps"].append(attempt)
    return attempt


def _merged_papers(previous: list[dict], incoming: list[dict]) -> list[dict]:
    # Never collapse contradictory versions into a single latest paper.
    by_version = {(p.get("id"), p.get("title"), p.get("abstract")): p for p in previous}
    for p in incoming:
        by_version.setdefault((p.get("id"), p.get("title"), p.get("abstract")), p)
    return list(by_version.values())


def record_search(context: ToolContext, state: dict, step: dict, result: ToolResult,
                  previous: dict, prior_papers: list[dict]) -> None:
    """Keep per-step observations intact and retain earlier versions and artifacts."""
    history = state.setdefault("search_history", [])
    trace = result.data.get("search_trace") or {}
    papers = _merged_papers(prior_papers, result.data.get("papers") or [])
    facts = search_facts(context.task, context.project, papers)
    state["search_facts"] = facts
    prior = history[-1]["covered"] if history else []
    gained = [t for t in facts["covered"] if t not in prior]
    params = context.arguments
    scope = search_constraints(context.task, context.project)
    query = trace.get("query", params.get("query", scope["query"] if result.status == "retryable_error" else ""))
    seen = state.setdefault("searched_queries", [])
    for q in [query, *trace.get("queries", [])]:
        if q and q not in seen:
            seen.append(q)
    kind = step.get("kind", "initial")
    reason = {"initial": "按已确认任务首检", "retry": "上次请求出现可重试错误",
              "supplement": "补检缺失项：" + "、".join(step.get("missing_targets") or [])}[kind]
    row = {
        "step_id": step["id"], "kind": kind, "query": query,
        "sources": params.get("sources", scope["sources"]) if query else [],
        "max_results": params.get("max_results", 12), "status": result.status, "reason": reason,
        **{k: facts[k] for k in ("covered", "missing", "conflicts", "work_count", "evidence_level")},
        "gained": gained, "revision_id": step.get("revision_id", ""), "stop_reason": "",
    }
    history.append(row)
    row["stop_reason"] = next_search(context, state)[1]
    if not previous:
        return
    artifacts = list(previous.get("artifacts") or [])
    if not artifacts and previous.get("artifact"):
        artifacts.append(previous["artifact"])
    if result.data.get("artifact"):
        artifacts.append(result.data["artifact"])
    output = context.outputs[SEARCH] = {
        **previous, **result.data, "tool_result_status": result.status,
        "search_facts": facts,
        "paper_count": len(papers), "papers": papers, "artifacts": artifacts,
        "errors": list(dict.fromkeys([*previous.get("errors", []), *result.data.get("errors", [])])),
    }
    if artifacts:
        output.update(artifact=artifacts[-1], artifact_id=artifacts[-1]["id"])
    context.papers = papers
    context.plan["papers"] = papers


def observation(state: dict, context: ToolContext) -> dict:
    """No free-form task text, project fields, article text, model rationale, or exception strings."""
    scope = search_constraints(context.task, context.project)
    last = state.get("last_observation") or {}
    data = last.get("data") or {}
    facts = state.get("search_facts") or {
        "covered": [], "missing": scope["targets"], "conflicts": [], "values": {},
        "work_count": 0, "record_count": 0, "evidence_level": "none",
    }
    suggested, _ = next_search(context, state)
    return {
        "research_task": scope["query"], "constraints": scope,
        "last_tool_result": {
            "tool": last.get("tool"), "status": last.get("status"),
            "retryable": last.get("status") == "retryable_error",
            "data": {k: v for k, v in data.items() if type(v) is int and k.endswith("_count")},
        },
        **facts,
        "search_history": [
            {key: item[key] for key in ("step_id", "query", "sources", "gained", "missing", "status")}
            for item in state.get("search_history", [])[-8:]
        ],
        "suggested_search": suggested,
        "completed_or_attempted_tools": sorted(context.outputs),
        "paper_count": len(context.papers),
        "artifact_created": bool(context.artifact_id),
        "consecutive_failures": int(state.get("consecutive_failures") or 0),
    }


def audit_projection(plan: dict) -> dict:
    state = plan.get("bounded_agent") or {}
    revisions = []
    for row in state.get("revision_history", []):
        validation = row.get("validation_result") or {}
        accepted = validation.get("status") == "accepted"
        applied = accepted and row.get("applied") is True
        revisions.append({
            "revision_id": row["revision_id"], "trigger": row["trigger"],
            "accepted": accepted, "applied": applied,
            "executed": bool(applied and row.get("executed_step_id")),
            "reasons": validation.get("reasons") or [],
        })
    return {
        "budget_usage": AgentBudgetUsage.from_state(state),
        "action_mode": state.get("action_mode", "unknown"),
        "search_history": state.get("search_history", []),
        "plan_revisions": revisions, "stop_reason": state.get("stop_reason", ""),
    }
