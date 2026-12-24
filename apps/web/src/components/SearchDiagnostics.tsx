import type { ApiAgentPlanStep, ApiAgentSearchTrace } from "@scholarflow/schemas";

// Search diagnostics are an allowlisted, server-produced projection. Never use a
// raw task, tool arguments, an exception, or project notes as a missing field.
const sensitive = /[\\/@\r\n]|(?:api[_ -]?key|token|password|secret|authorization|credential|密钥|密码|令牌|笔记|备注|private notes?)\s*[:：=]|\bbearer\s+|(?:sk-|gh[pousr]_|github_pat_|AKIA)[\w-]{6,}|[a-z0-9_+-]{40,}|\[(?:redacted|truncated)\]/i;

export function searchText(value: unknown) {
  return typeof value === "string" && !sensitive.test(value) ? value.trim() : "";
}

export function searchTerms(value: unknown): string[] {
  return Array.isArray(value) ? [...new Set(value.map(searchText).filter(Boolean))] : [];
}

export function ConceptCoverage({ matched, missing }: { matched: unknown; missing: unknown }) {
  if (!Array.isArray(matched) || !Array.isArray(missing) || [...matched, ...missing].some(item => !searchText(item))) {
    return <span>未记录概念覆盖或记录不可用</span>;
  }
  const hits = searchTerms(matched);
  const gaps = searchTerms(missing);
  if (!hits.length && !gaps.length) return <span>未记录概念覆盖</span>;
  return <>
    <span>命中概念：{hits.join("、") || "无"}</span>
    <span>缺失概念：{gaps.join("、") || "无"}</span>
  </>;
}

const searchLabels = {
  ok: "检索完成", partial: "检索部分完成", empty: "未命中", failed: "检索失败", blocked: "未发起检索",
};

export function sourceNames(value: unknown) {
  return searchTerms(value).flatMap(id => id === "arxiv" ? ["arXiv"] : id === "openalex" ? ["OpenAlex"] : []).join("、");
}

export function searchUnavailable(step: ApiAgentPlanStep) {
  if (step.tool !== "literature_search" && step.tool !== "direction_review") return false;
  const status = step.metrics?.search_trace?.status;
  return status === "failed" || status === "blocked" || step.status === "failed" ||
    ["fatal_error", "retryable_error", "blocked"].includes(String(step.metrics?.tool_result_status));
}

export function AgentSearchDetails({ tool, trace }: { tool: string; trace?: ApiAgentSearchTrace }) {
  if (tool !== "literature_search" && tool !== "direction_review") return null;
  if (!trace || typeof trace.status !== "string" || !Object.prototype.hasOwnProperty.call(searchLabels, trace.status)) {
    return <span>未记录检索明细</span>;
  }
  const { status } = trace;
  const blocked = status === "blocked";
  const fallback = searchText(trace.fallback_reason);
  const reason = searchText(trace.reason);
  const queries = searchTerms(trace.queries);
  const failedSources = sourceNames(trace.failed_sources);
  return (
    <section className="search-diagnostics" aria-label={tool === "literature_search" ? "文献检索记录" : "方向精读检索记录"}>
      <strong>{searchLabels[status]}{!blocked && trace.fallback_reason === "" ? " · 本轮任务" : ""}</strong>
      {reason ? <span>{reason}</span> : null}
      {!blocked && <>
        <span>主检索式：{searchText(trace.query) || "未记录或已隐藏"}</span>
        <span>检索来源：{sourceNames(trace.sources) || "未记录"}</span>
        {failedSources ? <span>失败来源：{failedSources}</span> : null}
        {fallback ? <span>回退原因：{fallback}</span> : null}
        {status !== "failed" && <ConceptCoverage matched={trace.matched_concepts} missing={trace.missing_concepts} />}
        {queries.length > 0 && <details>
          <summary>查看实际检索式（含扩展与缓存查询）</summary>
          <ol>{queries.map(query => <li key={query}>{query}</li>)}</ol>
        </details>}
      </>}
    </section>
  );
}
