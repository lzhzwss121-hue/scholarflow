import { Download } from "lucide-react";
import type { ApiAgentRevisionSummary, ApiAgentRunStatusResponse, ApiAgentSearchAttempt } from "@scholarflow/schemas";
import { searchText, searchTerms, sourceNames } from "./SearchDiagnostics";
import "./agentHistory.css";

const unavailable = "未记录或已隐藏";

function names(items: unknown) {
  if (!Array.isArray(items) || items.some(item => !searchText(item))) return unavailable;
  return searchTerms(items).join("、") || "无";
}

function reason(value: unknown) {
  const text = searchText(value);
  switch (text) {
    case "revision_has_no_effect": return "修订未改变计划";
    case "revision_cycle_detected": return "修订会造成循环";
    case "max_plan_revisions_budget_reached":
    case "max_plan_revisions budget reached": return "修订预算已耗尽";
    case "max_steps budget reached": return "步骤预算已耗尽";
    case "max_model_calls budget reached": return "模型调用预算已耗尽";
    case "max_runtime_seconds budget reached": return "运行时间已用尽";
    default: return text;
  }
}

function evidenceLabel(value: string) {
  switch (value) {
    case "abstract": return "摘要";
    case "metadata": return "元数据";
    case "none": return "无";
    default: return "未知";
  }
}

function revisionLabel(item: ApiAgentRevisionSummary) {
  if (item.accepted === false) return "未采纳";
  if (item.accepted !== true) return "采纳结果未知";
  if (item.applied !== true) return item.applied === false ? "已采纳，未应用" : "已采纳，是否应用未知";
  const execution = item.executed === true ? "首步已执行" : item.executed === false ? "首步未执行" : "首步执行情况未知";
  return `已采纳，已应用，${execution}`;
}

function RunBudget({ usage }: { usage: ApiAgentRunStatusResponse["budget_usage"] }) {
  if (!usage) return <span aria-label="执行预算">未记录执行预算</span>;
  const cost = usage.estimated_cost_usd;
  const limit = usage.max_cost_usd;
  return (
    <div className="agent-budget" role="group" aria-label="执行预算">
      <strong>执行预算 · 已用 / 上限</strong>
      <span>工具 {usage.steps_executed} / {usage.max_steps}</span>
      <span>模型调用 {usage.model_calls} / {usage.max_model_calls}</span>
      <span>计划修订 {usage.plan_revision_count} / {usage.max_replans}</span>
      <span>用时 {usage.runtime_seconds_used} / {usage.max_runtime_seconds} 秒</span>
      {limit != null || (cost != null && cost > 0) ? (
        <span>预估费用 {cost ?? "未记录"}{limit != null ? ` / ${limit}` : ""} 美元</span>
      ) : null}
    </div>
  );
}

function FinalReport({ status }: { status: ApiAgentRunStatusResponse }) {
  // The controller already passed this through bindAgentReport. Only export
  // that snapshot's Markdown, never a project-wide preview or raw plan JSON.
  const report = status.report_status === "final" ? status.artifact : null;
  const title = report?.title ?? (status.report_status === "draft" ? "草稿，尚未定稿"
    : status.report_status === "missing" ? "未生成" : "未知，无法核对归属");
  function download() {
    if (!report?.content_markdown) return;
    const data = new Blob([report.content_markdown], { type: "text/markdown;charset=utf-8" });
    const anchor = document.createElement("a");
    anchor.href = URL.createObjectURL(data);
    anchor.download = /^[\w.-]+\.md$/i.test(report.title) ? report.title : "scholarflow-report.md";
    anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(anchor.href), 0);
  }
  return (
    <div className="agent-final-report">
      <span data-testid="agent-report">最终报告：{title}</span>
      {report?.content_markdown?.trim() && (
        <button type="button" className="secondary-command" onClick={download}>
          <Download size={15} aria-hidden="true" /> 下载最终报告
        </button>
      )}
    </div>
  );
}

function Revision({ item, number }: { item: ApiAgentRevisionSummary; number: number }) {
  const reasons = searchTerms(item.reasons).map(reason);
  return <span>修订 {number}：{revisionLabel(item)}{reasons.length ? `（${reasons.join("、")}）` : ""}</span>;
}

function SearchRound({ attempt, number, revisions }: {
  attempt: ApiAgentSearchAttempt;
  number: number;
  revisions: ApiAgentRevisionSummary[];
}) {
  const revision = attempt.revision_id ? revisions.findIndex(item => item.revision_id === attempt.revision_id) : -1;
  const kind = attempt.kind === "initial" ? "首检" : attempt.kind === "supplement" ? "补检"
    : attempt.kind === "retry" ? "重试" : "检索";
  const completed = attempt.status === "success" || attempt.status === "partial";
  const empty = attempt.status === "blocked" && Boolean(searchText(attempt.query))
    && Array.isArray(attempt.gained) && !attempt.gained.length;
  const label = attempt.status === "retryable_error" ? "可重试错误" : attempt.status === "fatal_error" ? "检索失败"
    : empty ? "无新增覆盖" : attempt.status === "blocked" ? "受阻" : attempt.status === "partial" ? "部分完成"
    : attempt.status === "success" ? "工具完成" : "工具状态未知";
  const hasLimit = Number.isSafeInteger(attempt.max_results) && attempt.max_results > 0;
  const hasCount = Number.isSafeInteger(attempt.work_count) && attempt.work_count >= 0;
  return (
    <section aria-label={`第 ${number} 次检索`} className="search-diagnostics">
      <strong>{number}. {kind} · {label}</strong>
      {revision >= 0 && <Revision item={revisions[revision]} number={revision + 1} />}
      <span>{searchText(attempt.query) || unavailable}</span>
      <span>{sourceNames(attempt.sources) || "来源未知"}{hasLimit && ` · 上限 ${attempt.max_results} 篇`}</span>
      {attempt.reason && <span>{kind}原因：{reason(attempt.reason) || unavailable}</span>}
      {completed || empty ? <>
        <span>新增覆盖：{names(attempt.gained)} · 仍缺：{names(attempt.missing)}</span>
        <span>已覆盖：{names(attempt.covered)} · 冲突：{names(attempt.conflicts)}</span>
        <span>命中作品：{hasCount ? attempt.work_count : "未知"} · 证据层级：{evidenceLabel(attempt.evidence_level)}</span>
      </> : Array.isArray(attempt.missing) && attempt.missing.length > 0 && <span>仍缺：{names(attempt.missing)}</span>}
      {attempt.stop_reason && <span>检索停止：{reason(attempt.stop_reason) || unavailable}</span>}
    </section>
  );
}

export function AgentSearchHistory({ status }: { status: ApiAgentRunStatusResponse }) {
  const history = Array.isArray(status.search_history) ? status.search_history.filter(Boolean) : [];
  const revisions = Array.isArray(status.plan_revisions) ? status.plan_revisions.filter(Boolean) : [];
  const mode = status.action_mode === "model" ? "受限模型决策" : status.action_mode === "local" ? "本地固定流程"
    : status.action_mode === "fallback" ? "回退至本地固定流程" : "未记录决策来源";
  return (
    <section aria-label="检索与决策记录" className="agent-search-history">
      <strong>{mode}</strong>
      <RunBudget usage={status.budget_usage} />
      {history.length > 0 && <span>按检索轮次显示证据变化，覆盖不等于事实已核验。</span>}
      {history.map((attempt, index) => <SearchRound
        key={attempt.step_id || index}
        number={index + 1}
        attempt={attempt}
        revisions={revisions}
      />)}
      {/* Do not assign a rejected or unbound revision to an inferred search round. */}
      {revisions.map((item, index) => item.revision_id && history.some(attempt => attempt.revision_id === item.revision_id)
        ? null : <Revision key={item.revision_id || index} item={item} number={index + 1} />)}
      {status.stop_reason && <span>停止原因：{reason(status.stop_reason) || unavailable}</span>}
      <FinalReport status={status} />
    </section>
  );
}
