import { ArrowRight, ArrowUpRight, BookOpenText, Files, FlaskConical, Library, Search } from "lucide-react";
import type { ApiAgentPlanResponse, ApiAgentRunStatusResponse, ApiProject } from "@scholarflow/schemas";
import type { ViewId } from "../mockData";
import type { ApiStatus } from "../types/workflow";
import { AgentRunPanel } from "./AgentRunPanel";
import { isDemoProject } from "./shared/ProductViewRuntime";

const destinations = [
  { view: "paper-table", title: "检索论文", detail: "按研究方向筛选文献", icon: Search },
  { view: "direction-review", title: "方向精读", detail: "比较方法、结果与局限", icon: BookOpenText },
  { view: "paper-memory", title: "原文问答", detail: "追溯回答的引用与证据", icon: Library },
  { view: "gap-board", title: "研究决策", detail: "梳理研究空白与实验", icon: FlaskConical },
] as const;

// A fan of pages, drawn as a single family of curves. Decorative, not project data.
function PageIllustration() {
  return (
    <svg className="desk-illustration" viewBox="0 0 380 180" fill="none" aria-hidden="true">
      <circle cx="266" cy="90" r="75" fill="#d9e9df" />
      <g stroke="#357762" strokeWidth="1.15">
        {Array.from({ length: 23 }, (_, i) => (
          <path
            key={i}
            d={`M${12+4*i} ${132+i*1.65} C128 ${127-i*7.6} 137 ${-48+i*8.6} 210 ${96+i*2.9} C263 ${176-i*7.7} 310 ${156-i*7.3} 382 ${73+i*1.8}`}
          />
        ))}
      </g>
      <path d="M218 41h66m-33-33v66" stroke="#659885" strokeDasharray="2 4" />
      <circle cx="251" cy="41" r="5" fill="#bd6b39" />
    </svg>
  );
}

export function ProductHomeView({
  activeProject,
  agentBusy,
  agentPlan,
  agentRunStatus,
  agentTask,
  apiStatus,
  artifactCount,
  onAgentTaskChange,
  onCancelAgentRun,
  onCreateAgentPlan,
  onExecuteAgentRun,
  onSelectView,
  paperCount,
  projectCount,
}: {
  activeProject: ApiProject | null;
  agentBusy: boolean;
  agentPlan: ApiAgentPlanResponse | null;
  agentRunStatus: ApiAgentRunStatusResponse | null;
  agentTask: string;
  apiStatus: ApiStatus;
  artifactCount: number;
  onAgentTaskChange: (task: string) => void;
  onCancelAgentRun: () => void;
  onCreateAgentPlan: () => void;
  onExecuteAgentRun: () => void;
  onSelectView: (view: ViewId) => void;
  paperCount: number;
  projectCount: number;
}) {
  const connected = apiStatus === "online";
  const demo = isDemoProject(activeProject);
  const introduction = apiStatus === "checking"
    ? "正在连接本地研究工作区…"
    : !connected
      ? "API 未连接。请先启动本地后端服务，再刷新页面读取项目。"
      : demo
        ? "这是只读示例。创建自己的项目后，即可生成计划、运行工具并保存结果。"
        : activeProject
          ? activeProject.description || activeProject.keyword || "写下问题，先检查研究计划，再决定是否运行。"
          : projectCount ? "在项目菜单中选择已有项目，或新建一个研究方向。" : "检索论文、核对原文，把值得验证的想法变成实验计划。";

  return (
    <div className="dashboard-workbench">
      <section className="desk-cover" aria-labelledby="desk-heading">
        <PageIllustration />
        <div className="desk-copy">
          <p className="section-kicker">Research workspace</p>
          <h2 id="desk-heading">
            {activeProject?.title ?? (apiStatus === "offline" ? "工作区暂时离线" : projectCount ? "选择研究项目" : "开始你的研究")}
          </h2>
          <p>{introduction}</p>
          {activeProject && !demo ? (
            <div className="desk-library">
              <button type="button" disabled={!connected} onClick={() => onSelectView("paper-table")}>
                <Library size={16} /> 论文库 <strong>{connected ? paperCount : "—"}</strong><ArrowUpRight size={14} />
              </button>
              <span><Files size={16} /> 研究产物 <strong>{connected ? artifactCount : "—"}</strong></span>
            </div>
          ) : (
            <button type="button" className="desk-primary" onClick={() => onSelectView("new-project")}>
              {connected ? "新建研究项目" : "填写项目草稿"} <ArrowRight size={16} />
            </button>
          )}
        </div>
      </section>

      {activeProject ? (
        <AgentRunPanel
          activeProject={activeProject}
          agentBusy={agentBusy}
          agentPlan={agentPlan}
          agentRunStatus={agentRunStatus}
          agentTask={agentTask}
          apiStatus={apiStatus}
          onAgentTaskChange={onAgentTaskChange}
          onCancelAgentRun={onCancelAgentRun}
          onCreateAgentPlan={onCreateAgentPlan}
          onExecuteAgentRun={onExecuteAgentRun}
        />
      ) : null}

      <section className="desk-guide" aria-label="research workflow guide">
        <h2>{activeProject ? "常用工具" : "研究流程"}</h2>
        <div className="desk-links">
          {destinations.map(({ view, title, icon: Icon, detail }) => (
            <button key={view} type="button" disabled={!activeProject || !connected} onClick={() => onSelectView(view)}>
              <Icon size={20} />
              <strong>{title}</strong>
              <span>{detail}</span>
              {activeProject && connected ? <ArrowUpRight size={15} /> : null}
            </button>
          ))}
        </div>
      </section>
    </div>
  );
}
