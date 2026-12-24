"""Agent search audit: keep only the scoped queries and outcomes, never HTTP payloads."""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from scholarflow_api.agent_search_intent import AgentSearchIntent, search_concept_coverage
from scholarflow_api.literature import LiteratureSearchResult, PaperCandidate
from scholarflow_api.schemas import AgentSearchTrace


@dataclass
class SearchLog:
    intent: AgentSearchIntent
    attempts: list[dict[str, str]] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)

    def record(self, result: LiteratureSearchResult) -> None:
        self.attempts.extend(result.source_attempts)
        self.queries.extend(result.attempted_queries)

    def trace(self, papers: list[PaperCandidate]) -> AgentSearchTrace:
        calls = [item for item in self.attempts if item["status"] != "skipped"]
        failed = [item["source"] for item in calls if item["status"] == "failed"]
        matched, missing = search_concept_coverage(self.intent, papers)
        if self.intent.blocked_reason:
            status, reason = "blocked", self.intent.blocked_reason
        elif calls and len(failed) == len(calls):
            status, reason = "failed", "所有检索来源均请求失败，无法判断是否存在匹配论文。"
        elif failed:
            status, reason = "partial", "部分检索请求失败，仅展示已取得的结果。"
        elif not papers:
            status, reason = "empty", "未找到通过当前条件的新增论文。"
        elif missing:
            status, reason = "partial", "返回论文未覆盖全部检索概念。"
        else:
            status, reason = "ok", "检索完成，概念命中不代表已验证全文。"
        return AgentSearchTrace(
            status=status, reason=reason,
            query="" if self.intent.blocked_reason else self.intent.query,
            queries=list(dict.fromkeys(self.queries)),
            sources=list(dict.fromkeys(item["source"] for item in calls)),
            failed_sources=list(dict.fromkeys(failed)),
            fallback_reason=self.intent.fallback_reason,
            matched_concepts=matched, missing_concepts=missing,
        )


def search_json(payload: str, trace: AgentSearchTrace, *, memory_direction: str = "") -> str:
    data = json.loads(payload)
    data["search_trace"] = trace
    if memory_direction:
        data["memory_direction"] = memory_direction
    return json.dumps(data, ensure_ascii=False, indent=2)


def search_markdown(trace: AgentSearchTrace) -> str:
    return "\n".join((
        "", "", "## 本轮检索",
        f"- 主检索式：{trace['query']}",
        f"- 来源：{', '.join(trace['sources']) or '未记录'}",
        f"- 状态：{trace['status']} · {trace['reason']}",
        f"- 回退原因：{trace['fallback_reason'] or '未回退'}",
        f"- 命中概念：{', '.join(trace['matched_concepts']) or '无'}",
        f"- 缺失概念：{', '.join(trace['missing_concepts']) or '无'}",
        f"- 实际检索式（含扩展和缓存查询）：{'；'.join(trace['queries']) or '未记录'}",
    ))
