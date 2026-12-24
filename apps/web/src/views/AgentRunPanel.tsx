import { ListChecks, Play, X } from "lucide-react";
import type {
  ApiAgentPlanResponse,
  ApiAgentPlanStep,
  ApiAgentRunStatusResponse,
  ApiProject,
} from "@scholarflow/schemas";
import { toPlanStatus } from "../lib/artifactHydration";
import { AgentSearchDetails, searchUnavailable } from "../components/SearchDiagnostics";
import { AgentSearchHistory } from "../components/AgentSearchHistory";
import { executionLabel, independentCount } from "../lib/decisionState";
import type { ApiStatus } from "../types/workflow";
import {
  StatusIcon,
  formatArtifactDate,
  isDemoProject,
} from "./shared/ProductViewRuntime";

export function AgentRunPanel({
  activeProject,
  agentBusy,
  agentPlan,
  agentRunStatus,
  agentTask,
  apiStatus,
  onAgentTaskChange,
  onCancelAgentRun,
  onCreateAgentPlan,
  onExecuteAgentRun,
}: {
  activeProject: ApiProject | null;
  agentBusy: boolean;
  agentPlan: ApiAgentPlanResponse | null;
  agentRunStatus: ApiAgentRunStatusResponse | null;
  agentTask: string;
  apiStatus: ApiStatus;
  onAgentTaskChange: (task: string) => void;
  onCancelAgentRun: () => void;
  onCreateAgentPlan: () => void;
  onExecuteAgentRun: () => void;
}) {
  const isDemo = isDemoProject(activeProject);
  const visibleRunStatus = agentRunStatus?.status ?? agentPlan?.status ?? "idle";
  const isRunning = visibleRunStatus === "running";
  const canPlan = Boolean(
    activeProject && !isDemo && !agentBusy && !isRunning && apiStatus === "online" && agentTask.trim(),
  );
  const stalePlan =
    agentPlan &&
    visibleRunStatus === "planned" &&
    (agentPlan.task.trim() !== agentTask.trim() || agentPlan.project_id !== activeProject?.id);
  const canExecute = canPlan && visibleRunStatus === "planned" && !stalePlan;
  const canCancel = Boolean(agentPlan && isRunning && apiStatus === "online" && !isDemo);
  const isDemoMode = Boolean(agentPlan?.steps.some((step) => step.tool === "search_mock_papers"));
  const disabledReason = isDemo
    ? "示例项目只读，请先创建研究项目。"
    : apiStatus !== "online"
      ? "API 未连接。"
      : !agentTask.trim() ? "请填写研究任务。" : "";
  const planHint = stalePlan
    ? "任务或项目已变更，请重新生成计划。"
    : isRunning
      ? "取消后，当前工具结束时停止。"
      : canExecute ? "请核对下方计划，确认后开始执行。"
      : agentRunStatus ? "本次运行已结束。再次执行请生成新计划。"
      : "先生成计划，确认后再执行研究步骤。";

  return (
    <section className="agent-run-panel" aria-label="research workflow run">
      <div className="agent-run-header">
        <div>
          <h2>研究任务 <small>Research Agent</small></h2>
          {agentPlan ? <span className="desk-run-id">Run {agentPlan.run_id}</span> : null}
        </div>
        <div className="agent-run-badges">
          {agentPlan ? (
            <span className={`tool-mode-badge ${isDemoMode ? "demo" : "real"}`}>
              {isDemoMode ? "Demo Mode" : "Real Tools"}
            </span>
          ) : null}
          {agentPlan ? <span className={`run-status ${visibleRunStatus}`}>{visibleRunStatus}</span> : null}
        </div>
      </div>

      <label className="agent-task-field">
        <textarea
          aria-label="任务"
          aria-describedby="task-hint"
          placeholder="输入研究问题、范围和要验证的假设…"
          readOnly={isDemo || isRunning || agentBusy}
          value={agentTask}
          onChange={(event) => onAgentTaskChange(event.target.value)}
        />
      </label>

      <div className="agent-action-row">
        <span className="desk-hint" id="task-hint" aria-live="polite">{disabledReason || planHint}</span>
        <button
          className={canExecute ? "secondary-command" : "desk-primary"}
          disabled={!canPlan}
          title={disabledReason}
          type="button"
          onClick={onCreateAgentPlan}
        >
          <ListChecks size={17} />
          生成计划
        </button>
        <button className={canExecute ? "desk-primary" : "secondary-command"} disabled={!canExecute} title={disabledReason} type="button" onClick={onExecuteAgentRun}>
          <Play size={17} />
          {isRunning ? "执行中" : "确认执行"}
        </button>
        {isRunning ? (
          <button className="secondary-command" disabled={!canCancel} type="button" onClick={onCancelAgentRun}>
            <X size={17} />
            取消运行
          </button>
        ) : null}
      </div>

      {agentPlan ? (
        <div className="agent-plan-box">
          <p><strong>计划对应的任务：</strong>{agentPlan.task}</p>
          <p>{agentPlan.rationale}</p>
          <div className="agent-run-progress" aria-label="model provider status">
            <strong>
              模型 provider：
              {!agentPlan.model_call
                ? "Legacy record / 未保存模型审计"
                : agentPlan.model_call.response_status === "success"
                ? `${agentPlan.model_call.provider} / ${agentPlan.model_call.model}`
                : agentPlan.model_call.fallback_reason
                  ? `Local fallback / ${agentPlan.model_call.fallback_reason}`
                  : `${agentPlan.model_call.provider} / ${agentPlan.model_call.model}`}
            </strong>
            <span>
              {(agentRunStatus?.execution_mode ?? agentPlan.execution_mode) === "bounded_observe_reason_act"
                ? "执行模式：受限模型选择。只能在已授权范围和预算内按缺项补检。"
                : "执行模式：确定性工具图。按已确认的计划执行。"}
              证据等级、拒答和实验就绪状态由程序判定。
            </span>
            <span aria-label="计划生成时的外部传输">
              计划生成：
              {!agentPlan.model_call
                ? "历史记录缺少模型调用信息，外部传输状态未知。"
                : agentPlan.model_call.external_data_sent
                ? `已向 ${agentPlan.model_call.requested_provider || agentPlan.model_call.provider} 发送任务与项目上下文。`
                : "未向外部模型发送数据。"}
            </span>
          </div>
          {agentRunStatus && visibleRunStatus !== "planned" ? (
            <div className="agent-run-progress" aria-label="agent run progress">
              <strong>{agentRunStatus.run_status_summary || `Bounded Research Agent ${agentRunStatus.status}`}</strong>
              <span aria-live="polite" data-testid="agent-run-current-tool">
                {agentRunStatus.status === "running"
                  ? `Timeline、artifacts 和 workflow steps 正在刷新${agentRunStatus.current_tool ? `；当前工具：${agentRunStatus.current_tool}` : ""}`
                  : `最终状态：${agentRunStatus.status}`}
              </span>
              <AgentOutcome status={agentRunStatus} />
              <AgentSearchHistory status={agentRunStatus} />
              <div className="agent-run-time-grid" aria-label="agent run timestamps">
                <span>排队：{formatArtifactDate(agentRunStatus.queued_at ?? "")}</span>
                <span>启动：{formatArtifactDate(agentRunStatus.started_at ?? "")}</span>
                <span>心跳：{formatArtifactDate(agentRunStatus.last_heartbeat ?? agentRunStatus.updated_at)}</span>
                {agentRunStatus.completed_at ? (
                  <span>完成：{formatArtifactDate(agentRunStatus.completed_at)}</span>
                ) : null}
              </div>
              {agentRunStatus.warnings.length ? (
                <ul>
                  {agentRunStatus.warnings.slice(0, 3).map((warning) => (
                    <li key={warning}>{warning}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
          <div className="agent-plan-list">
            {agentPlan.steps.map((step) => (
              <div className="agent-plan-row" key={step.id}>
                <StatusIcon status={toPlanStatus(step.status)} />
                <div>
                  <strong>{step.title}</strong>
                  <span>{step.tool} · {step.status}{formatAgentStepMetrics(step, agentRunStatus)}</span>
                  {agentRunStatus && step.metrics?.tool_result_status
                    ? <AgentSearchDetails tool={step.tool} trace={step.metrics.search_trace} /> : null}
                </div>
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </section>
  );
}

function AgentOutcome({ status }: { status: ApiAgentRunStatusResponse }) {
  const decisionMetrics = status.steps.find(step => step.tool === "research_decision")?.metrics ?? {};
  const report = status.report_status === "final" && status.artifact
    ? status.artifact.title
    : status.report_status === "draft" ? "草稿，尚未定稿"
    : status.report_status === "missing" ? "未生成"
    : "未知，无法核对归属";
  const field = (key: string) => {
    const value = status.summary_metrics?.[key];
    if (typeof value !== "string" || !value || value === "unknown") return "未知";
    return value === "not_run" ? "未执行" : value;
  };
  return (
    <div className="agent-outcome">
      <span data-testid="agent-evidence">研究证据：{field("evidence_status")}</span>
      <span data-testid="agent-experiment">实验就绪：{experimentLabel(field("experiment_status"), decisionMetrics)}</span>
      <span data-testid="agent-report">最终报告：{report}</span>
      {status.artifact_refs?.length ? (
        <details data-testid="agent-intermediate">
          <summary>{status.report_status === "unknown" ? "历史文件（归属未核实）" : "中间产物"} · {status.artifact_refs.length}</summary>
          <ul>
            {status.artifact_refs.map(ref => <li key={ref.id}>{ref.title}</li>)}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

function experimentLabel(status: string, metrics: Record<string, unknown>) {
  const missing = metrics.missing_execution_fields;
  if (status === "ready" && (!Array.isArray(missing) || missing.length > 0)) return "待核对";
  return status;
}

function formatAgentStepMetrics(step: ApiAgentPlanStep, run: ApiAgentRunStatusResponse | null): string {
  const metrics = step.metrics ?? {};
  const fragments: string[] = [];
  if (typeof metrics.tool_result_status === "string") {
    fragments.push(`工具：${metrics.tool_result_status}`);
  } else if (step.tool !== "create_plan" && run && !["planned", "running"].includes(run.status)) {
    fragments.push(run.report_status === "unknown" ? "工具记录未知" : "未执行");
  }
  if (typeof metrics.review_status === "string") {
    fragments.push(metrics.review_status);
  }
  if (typeof metrics.experiment_status === "string") {
    fragments.push(`实验 ${experimentLabel(metrics.experiment_status, metrics)}`);
  }
  if (typeof metrics.warning_count_unique === "number" && metrics.warning_count_unique > 0) {
    const rawCount =
      typeof metrics.warning_count_raw === "number"
        ? metrics.warning_count_raw
        : metrics.warning_count_unique;
    fragments.push(
      rawCount === metrics.warning_count_unique
        ? `${metrics.warning_count_unique} 条警告`
        : `${metrics.warning_count_unique} 类警告（原始 ${rawCount} 条）`,
    );
  } else if (typeof metrics.warning_count === "number" && metrics.warning_count > 0) {
    fragments.push(`${metrics.warning_count} 条警告`);
  }
  if (!searchUnavailable(step)) {
    if (typeof metrics.round_read_count === "number") {
      fragments.push(`本轮可靠阅读 ${metrics.round_read_count} 篇`);
    } else if (typeof metrics.paper_count === "number") {
      fragments.push(`本步骤返回 ${metrics.paper_count} 篇`);
    }
  }
  if (typeof metrics.total_read_count === "number") {
    fragments.push(`累计可靠阅读 ${metrics.total_read_count} 篇`);
  }
  if (typeof metrics.off_topic_count === "number" && metrics.off_topic_count > 0) {
    fragments.push(`过滤离题 ${metrics.off_topic_count} 篇`);
  }
  const works = independentCount(metrics.independent_work_count);
  const conflicts = independentCount(metrics.conflicted_gap_group_count);
  if (works !== undefined) {
    fragments.push(`独立作品 ${works}`);
  } else if (typeof metrics.gap_evidence_paper_count === "number") {
    fragments.push(`证据记录 ${metrics.gap_evidence_paper_count} 条，独立作品数待核对`);
  }
  if (conflicts !== undefined) fragments.push(`冲突证据 ${conflicts} 组`);
  if (Array.isArray(metrics.missing_execution_fields) && metrics.missing_execution_fields.length) {
    const names = metrics.missing_execution_fields.map(executionLabel);
    fragments.push(`待补：${names.join("、")}`);
  }
  return fragments.length ? ` · ${fragments.join(" · ")}` : "";
}
