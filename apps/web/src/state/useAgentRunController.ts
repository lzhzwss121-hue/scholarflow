import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type MutableRefObject,
} from "react";
import type {
  ApiAgentPlanResponse,
  ApiAgentRunStatusResponse,
  ApiArtifact,
  ApiProject,
  ApiWorkflowStepState,
} from "@scholarflow/schemas";
import { getArtifact, isAbortError } from "../apiClient";
import { bindAgentReport, restoreAgentPlan } from "../lib/artifactHydration";
import {
  cancelAgentRun,
  createAgentPlan,
  executeAgentRun,
  getAgentRunStatus,
} from "../services/agentService";
import type { RequestGuard } from "./useRequestCoordinator";

type AgentRunControllerOptions = {
  activeProject: ApiProject | null;
  activeProjectIdRef: MutableRefObject<string | null>;
  applyBackendWorkflowSteps: (
    steps: ApiWorkflowStepState[] | undefined,
  ) => void;
  beginAgentRequest: () => RequestGuard;
  blockDemoProjectAction: () => void;
  formatApiFailure: (error: unknown, fallback: string) => string;
  isDemoProject: (
    projectOrId: ApiProject | string | undefined | null,
  ) => boolean;
  loadProjectResources: (
    projectId: string,
    guard: RequestGuard,
  ) => Promise<void>;
  onArtifact: (artifact: ApiArtifact) => void;
  refreshProjectResources: (projectId: string) => Promise<void>;
  setApiMessage: (message: string) => void;
};

const INITIAL_AGENT_TASK =
  "请根据我的研究方向检索相关论文，对比已有方法的局限，提出一个可以验证的研究问题。";

function selectedRun(projectId: string, plan?: ApiAgentPlanResponse) {
  // Store identifiers only. Never replay a task or trust old browser snapshots.
  const key = "scholarflow.agentRun:" + projectId;
  try {
    if (plan) {
      window.sessionStorage.setItem(key, JSON.stringify([plan.run_id, plan.artifact.id]));
      return null;
    }
    const ids: unknown = JSON.parse(window.sessionStorage.getItem(key) ?? "null");
    if (Array.isArray(ids) && ids.length === 2 &&
        ids.every(id => typeof id === "string" && /^[\w-]+$/.test(id))) {
      return { runId: String(ids[0]), planId: String(ids[1]) };
    }
  } catch {
    // Browser storage is optional; the current execution still works.
  }
  return null;
}

export function useAgentRunController({
  activeProject,
  activeProjectIdRef,
  applyBackendWorkflowSteps,
  beginAgentRequest,
  blockDemoProjectAction,
  formatApiFailure,
  isDemoProject,
  loadProjectResources,
  onArtifact,
  refreshProjectResources,
  setApiMessage,
}: AgentRunControllerOptions) {
  const [agentTask, setAgentTask] = useState(INITIAL_AGENT_TASK);
  const [agentPlan, setAgentPlan] =
    useState<ApiAgentPlanResponse | null>(null);
  const [agentBusy, setAgentBusy] = useState(false);
  const [agentRunStatus, setAgentRunStatus] =
    useState<ApiAgentRunStatusResponse | null>(null);
  const [agentRunWarnings, setAgentRunWarnings] = useState<string[]>([]);
  const pollingRef = useRef<number | null>(null);
  const pollRequest = useRef<AbortController | null>(null);

  const stopPolling = useCallback(() => {
    pollRequest.current?.abort();
    pollRequest.current = null;
    if (pollingRef.current !== null) {
      window.clearInterval(pollingRef.current);
      pollingRef.current = null;
    }
  }, []);

  useEffect(() => {
    if (!activeProject || isDemoProject(activeProject)) return;
    const selected = selectedRun(activeProject.id);
    if (!selected) return;
    const guard = beginAgentRequest();
    setAgentBusy(true);
    void Promise.all([
      getArtifact(selected.planId, { signal: guard.signal }),
      getAgentRunStatus(selected.runId, { signal: guard.signal }),
    ]).then(([artifact, status]) => {
      if (!guard.isCurrent() || activeProjectIdRef.current !== activeProject.id) return;
      const plan = restoreAgentPlan(artifact, status, activeProject);
      if (!plan || status.run_id !== selected.runId || artifact.id !== selected.planId) {
        setApiMessage("无法核对当前项目与运行计划的归属，已跳过恢复。");
        setAgentBusy(false);
        return;
      }
      setAgentTask(plan.task);
      applySnapshot(plan, status);
      if (status.status === "running") startPolling(plan, false);
    }).catch(error => {
      if (guard.isCurrent()) {
        setAgentBusy(false);
        setApiMessage(formatApiFailure(error, "无法恢复上次运行，请核对 API。"));
      }
    }).finally(guard.finish);
    // A background resources refresh must not trigger another restore.
  }, [activeProject?.id]);

  useEffect(() => stopPolling, [stopPolling]);

  function applySnapshot(
    plan: ApiAgentPlanResponse,
    raw: ApiAgentRunStatusResponse,
  ) {
    if (activeProjectIdRef.current !== plan.project_id) return false;
    if (raw.run_id !== plan.run_id || (raw.project_id && raw.project_id !== plan.project_id) ||
        (raw.plan_artifact_id && raw.plan_artifact_id !== plan.artifact.id)) {
      stopPolling();
      setAgentBusy(false);
      setApiMessage("运行状态与当前计划不匹配，已停止刷新。");
      return false;
    }
    const status = bindAgentReport(plan, raw);
    if (status.status !== "running") {
      stopPolling();
      setAgentBusy(false);
    }
    setAgentRunStatus(status);
    setAgentRunWarnings(status.warnings ?? []);
    applyBackendWorkflowSteps(status.workflow_steps);
    if (status.artifact) {
      onArtifact(status.artifact);
    }
    setAgentPlan({
      ...plan,
      agent_label: status.agent_label ?? plan.agent_label,
      execution_mode: status.execution_mode ?? plan.execution_mode,
      model_call: status.model_call ?? plan.model_call,
      status: status.status,
      steps: status.steps,
    });
    const statusMessage =
      status.run_status_summary ||
      `Bounded Research Agent ${status.status}`;
    setApiMessage(
      status.current_tool && status.status === "running"
        ? `${statusMessage} 当前工具：${status.current_tool}`
        : statusMessage,
    );
    return true;
  }

  function startPolling(plan: ApiAgentPlanResponse, immediate = true) {
    stopPolling();
    const projectId = plan.project_id;
    const controller = new AbortController();
    pollRequest.current = controller;
    let inFlight = false;
    const poll = async () => {
      if (inFlight || controller.signal.aborted || activeProjectIdRef.current !== projectId) {
        return;
      }
      inFlight = true;
      try {
        const status = await getAgentRunStatus(plan.run_id, { signal: controller.signal });
        if (controller.signal.aborted || !applySnapshot(plan, status)) return;
        await refreshProjectResources(projectId);
      } catch (error) {
        if (!controller.signal.aborted && !isAbortError(error)) {
          setApiMessage(
            formatApiFailure(
              error,
              "轮询 Bounded Research Agent 状态失败，请查看 API 日志。",
            ),
          );
        }
      } finally {
        inFlight = false;
      }
    };
    if (immediate) void poll();
    pollingRef.current = window.setInterval(() => {
      void poll();
    }, 1500);
  }

  async function createPlan() {
    if (!activeProject) {
      setApiMessage("没有可运行的项目，请先创建项目或启动 API。");
      return;
    }
    if (isDemoProject(activeProject.id)) {
      blockDemoProjectAction();
      return;
    }

    const projectId = activeProject.id;
    const guard = beginAgentRequest();
    setAgentBusy(true);
    setApiMessage("正在生成 Research Plan...");
    try {
      const plan = await createAgentPlan(
        {
          project_id: projectId,
          task: agentTask,
        },
        { signal: guard.signal },
      );
      if (
        !guard.isCurrent() ||
        activeProjectIdRef.current !== projectId
      ) {
        return;
      }
      if (plan.project_id !== projectId || plan.artifact?.project_id !== projectId ||
          plan.task.trim() !== agentTask.trim() || plan.status !== "planned") {
        setApiMessage("返回计划与当前项目或任务不一致，请重新生成计划。");
        return;
      }
      setAgentPlan(plan);
      selectedRun(projectId, plan);
      setAgentRunStatus(null);
      setAgentRunWarnings([]);
      onArtifact(plan.artifact);
      setApiMessage(`Research Plan 已生成，run: ${plan.run_id}`);
      await loadProjectResources(projectId, guard);
    } catch (error) {
      if (!isAbortError(error) && guard.isCurrent()) {
        setApiMessage(
          formatApiFailure(
            error,
            "生成 Research Plan 失败，请确认 API 与 SQLite 工作区可用。",
          ),
        );
      }
    } finally {
      if (guard.isCurrent()) setAgentBusy(false);
      guard.finish();
    }
  }

  async function executeRun() {
    if (!agentPlan) {
      setApiMessage("请先生成 Research Plan。");
      return;
    }
    if (agentPlan.project_id !== activeProjectIdRef.current || agentPlan.task.trim() !== agentTask.trim()) {
      setApiMessage("任务或项目已变更，请重新生成计划。");
      return;
    }
    if (
      isDemoProject(agentPlan.project_id) ||
      isDemoProject(activeProject)
    ) {
      blockDemoProjectAction();
      return;
    }

    const guard = beginAgentRequest();
    setAgentBusy(true);
    stopPolling();
    try {
      const result = await executeAgentRun(
        agentPlan.run_id,
        { confirmed: true },
        { signal: guard.signal },
      );
      if (
        !guard.isCurrent() ||
        activeProjectIdRef.current !== agentPlan.project_id
      ) {
        return;
      }
      const applied = applySnapshot(agentPlan, {
        ...result,
        warnings: result.warnings ?? [],
        artifact_refs: result.artifact_refs ?? [],
        workflow_steps: result.workflow_steps ?? [],
        current_tool:
          result.current_tool ??
          result.steps.find((step) => step.status === "running")?.tool ??
          "",
        updated_at: result.updated_at ?? new Date().toISOString(),
      });
      if (!applied) return;
      if (result.status === "running") {
        startPolling(agentPlan);
      } else {
        await refreshProjectResources(agentPlan.project_id);
      }
    } catch (error) {
      if (!isAbortError(error) && guard.isCurrent()) {
        setApiMessage(
          formatApiFailure(
            error,
            "执行 Bounded Research Agent 失败，请查看 API 日志。",
          ),
        );
        setAgentBusy(false);
      }
    } finally {
      guard.finish();
    }
  }

  async function cancelRun() {
    if (!agentPlan) return;
    const controller = pollRequest.current;
    try {
      const status = await cancelAgentRun(agentPlan.run_id);
      if (controller?.signal.aborted || !applySnapshot(agentPlan, status)) return;
      await refreshProjectResources(agentPlan.project_id);
    } catch (error) {
      if (!controller?.signal.aborted && !isAbortError(error)) {
        setApiMessage(
          formatApiFailure(
            error,
            "取消 Bounded Research Agent 失败，请查看 API 日志。",
          ),
        );
      }
    }
  }

  function reset() {
    stopPolling();
    setAgentTask(INITIAL_AGENT_TASK);
    setAgentPlan(null);
    setAgentRunStatus(null);
    setAgentRunWarnings([]);
    setAgentBusy(false);
  }

  return {
    agentBusy,
    agentPlan,
    agentRunStatus,
    agentRunWarnings,
    agentTask,
    cancelRun,
    createPlan,
    executeRun,
    reset,
    setAgentTask,
    stopPolling,
  };
}
