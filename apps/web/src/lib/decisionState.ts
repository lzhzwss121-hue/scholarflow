import type { ApiGapDecision, ApiResearchDecisionResponse } from "@scholarflow/schemas";

export const readinessFieldLabels: Record<string, string> = {
  anchor: "论文锚点",
  annotation: "人工标注",
  baseline: "对比基线",
  code_or_api: "代码或 API",
  compute: "设备与算力",
  dataset: "数据集",
  metric: "评估指标",
  model_version: "模型版本",
  resource_budget: "资源预算",
  run_protocol: "运行协议",
  sample_size: "样本量",
  seed: "随机种子",
  stopping_threshold: "停止阈值",
  success_threshold: "成功阈值",
};

export function independentCount(value: unknown): number | undefined {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : undefined;
}

export function executionLabel(key: string) {
  return key === "goal_constraints" ? "目标硬约束" : readinessFieldLabels[key] ?? "其他执行条件";
}

function normalizeGap(gap: ApiGapDecision): ApiGapDecision {
  const count = independentCount(gap.independent_work_count);
  const ids = new Set(Array.isArray(gap.work_ids) ? gap.work_ids.filter(Boolean) : []);
  if (gap.support_status === "conflicted" || (gap.conflict_detected && gap.support_status === "corroborated")) {
    return { ...gap, support_status: "conflicted", confidence: "low", conflict_detected: true };
  }
  if (gap.support_status === "corroborated" && (count === undefined || count < 2 || ids.size !== count)) {
    return { ...gap, support_status: count === 1 ? "single_source" : "insufficient", confidence: "low" };
  }
  return gap;
}

// Apply the same trust boundary to a fresh response and to an immutable saved snapshot.
// Never promote an old "ready" label from paper text or by counting source records.
export function normalizeResearchDecision(input: ApiResearchDecisionResponse): ApiResearchDecisionResponse {
  const plan = input.experiment;
  const gaps = input.gaps.map(normalizeGap);
  const quality = input.evidence_quality ?? {};
  const paperFields = ["anchor", "dataset", "baseline", "metric"];
  const details = plan.execution_details ?? {};
  const complete = Object.keys(readinessFieldLabels).every(key => {
    const item = details[key];
    return item?.subject === (paperFields.includes(key) ? "paper" : "project")
      && ((item.status === "ready" && item.value?.trim() && item.source?.trim())
        || (key === "annotation" && item.status === "not_required"));
  });
  const hardFailure = ["blocked", "mismatch", "excluded"].includes(String(plan.goal_alignment?.status))
    || details.goal_constraints?.status === "blocked";
  const hasAnchor = plan.anchor_paper_id && plan.claim && plan.dataset && plan.baseline && plan.metrics?.length;
  const status = plan.status === "blocked" || hardFailure || !hasAnchor
    ? "blocked" : plan.status === "ready" && complete ? "ready" : "partial";
  const supported = (independentCount(quality.independent_work_count) ?? 0) >= 2
    && gaps.some(gap => gap.support_status === "corroborated")
    && !gaps.some(gap => gap.conflict_detected);
  const warnings = [...(input.warnings ?? [])];
  if (quality.independent_work_count == null || (plan.status === "ready" && !complete)) {
    warnings.push("历史记录缺少作品身份或项目执行条件，请重新生成研究决策以核对。");
  }
  return {
    ...input,
    gaps,
    warnings,
    decision_status: input.decision_status === "blocked" ? "blocked"
      : input.decision_status === "complete" && supported && status === "ready" ? "complete" : "partial",
    experiment: {
      ...plan, status,
      metrics: plan.metrics ?? [], timeline: plan.timeline ?? [], ablations: plan.ablations ?? [],
      unblock_suggestions: plan.unblock_suggestions ?? [],
    },
  };
}
