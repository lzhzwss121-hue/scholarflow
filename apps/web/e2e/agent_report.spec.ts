import { expect, test, type Page } from "@playwright/test";

const timestamp = "2026-07-02T00:00:00+00:00";
const project = {
  id: "project_reports", title: "Report binding", keyword: "restoration", active_session_id: "session_reports",
  stage: "workflow-run", workflow: "survey-to-experiment", created_at: timestamp, updated_at: timestamp,
};
const runId = "run_reports";
const base = { run_id: runId, project_id: project.id, plan_artifact_id: "plan_id" };
const steps = [
  ["literature_search", "done"], ["direction_review", "blocked"], ["research_memory_query", "blocked"],
  ["research_decision", "blocked"], ["save_artifact", "done"], ["update_timeline", "done"],
].map(([tool, status]) => ({
  id: tool, tool, title: tool, detail: tool, status,
  metrics: status === "done" ? { tool_result_status: "success", ...(tool === "save_artifact" ? { artifact_id: "report_id" } : {}) } : {},
}));
const plan = {
  provider: "local", execution_mode: "deterministic_tool_graph", rationale: "Run only confirmed steps.",
  steps: steps.map(step => ({ ...step, status: "queued" })),
};
const intermediate = { id: "mid", title: "empty_search.md", kind: "markdown", created_at: timestamp };
const metrics = { evidence_status: "no_reliable_hit", experiment_status: "not_run" };
const report = {
  ...base, status: "partial", producer: "save_artifact", artifact_role: "final_report", summary_metrics: metrics,
  result_artifact_id: "report_id", report_status: "final", plan: { steps },
};
const artifact = {
  id: "report_id", project_id: project.id, title: "report.md", kind: "markdown",
  content_json: JSON.stringify(report), content_markdown: "# Partial report",
  diff: "", created_at: timestamp, updated_at: timestamp,
};
const terminal = {
  ...base, status: "partial", steps, artifact, result_artifact_id: artifact.id, report_status: "final",
  paper_count: 0, summary_metrics: metrics, run_status_summary: "no_reliable_hit",
  warnings: [], artifact_refs: [intermediate], workflow_steps: [], updated_at: timestamp, completed_at: timestamp,
};
const running = {
  ...terminal, status: "running", artifact: null, result_artifact_id: null, report_status: "draft",
  summary_metrics: {}, run_status_summary: "saving draft", completed_at: null, steps: plan.steps,
};

async function prepare(page: Page, execute: object) {
  const planArtifact = { ...artifact, id: base.plan_artifact_id, title: "plan.md", content_json: "" };
  const unrelated = { ...artifact, id: "foreign", title: "agent_run_previous.md" };
  let executions = 0;
  await page.route("**/health", route => route.fulfill({ json: { status: "ok" } }));
  await page.route("**/projects", route => route.fulfill({ json: [project] }));
  await page.route("**/projects/*/**", route => route.fulfill({
    json: route.request().url().endsWith("/latest") ? null
      : route.request().url().endsWith("/artifacts/summary") ? [unrelated] : [],
  }));
  await page.route("**/artifacts/foreign", route => route.fulfill({ json: unrelated }));
  await page.route("**/agent/plan", route => {
    const task = route.request().postDataJSON().task;
    planArtifact.content_json = JSON.stringify({ run_id: runId, task, plan });
    return route.fulfill({ json: { ...base, ...plan, task, status: "planned", artifact: planArtifact } });
  });
  await page.route("**/artifacts/plan_id", route => route.fulfill({ json: planArtifact }));
  await page.route(`**/agent/runs/${runId}/execute`, route => {
    executions++;
    return route.fulfill({ json: execute });
  });
  await page.goto("/#dashboard");
  const panel = page.locator(".agent-run-panel");
  await panel.getByRole("button", { name: "生成计划", exact: true }).click();
  await panel.getByRole("button", { name: "确认执行", exact: true }).click();
  return { panel, executions: () => executions };
}

test("partial run keeps its own report, not-run steps, terminal scroll and status on reload", async ({ page }) => {
  let polls = 0;
  let finish!: () => void;
  const pending = new Promise<void>(resolve => { finish = resolve; });
  await page.route(`**/agent/runs/${runId}`, async route => {
    polls++;
    await pending;
    await route.fulfill({ json: terminal });
  });
  const { panel, executions } = await prepare(page, running);
  await expect.poll(() => polls).toBe(1);
  await expect(panel.getByTestId("agent-report")).toContainText("草稿");
  const main = page.locator(".workflow-main");
  const top = await main.evaluate(el => { el.scrollTop = 250; return el.scrollTop; });
  expect(top).toBeGreaterThan(100);
  finish();
  for (const count of [1, 2]) {
    if (count === 2) await page.reload();
    await expect(panel.locator(".run-status.partial")).toBeVisible();
    await expect(panel.getByTestId("agent-report")).toHaveText("最终报告：report.md");
    await expect(panel.getByTestId("agent-evidence")).toContainText("no_reliable_hit");
    await expect(panel.getByLabel("检索与决策记录")).toContainText("未记录决策来源");
    await expect(panel.getByTestId("agent-experiment")).toContainText("未执行");
    const intermediateFiles = panel.getByTestId("agent-intermediate");
    await intermediateFiles.locator("summary").click();
    await expect(intermediateFiles.getByText("empty_search.md")).toBeVisible();
    await expect(panel.locator(".agent-plan-row .status.done")).toHaveCount(3);
    await expect(panel.locator(".agent-plan-row").filter({ hasText: "direction_review" })).toContainText("blocked");
    await expect(panel.locator(".agent-plan-row").filter({ hasText: "direction_review" })).toContainText("未执行");
    await expect(panel).not.toContainText("search_mock_papers");
    await page.waitForTimeout(1700);
    expect(polls).toBe(count);
    expect(executions()).toBe(1);
    if (count === 1) expect(await main.evaluate(el => el.scrollTop)).toBeGreaterThanOrEqual(top - 20);
    await page.getByRole("button", { name: /研究轨迹/ }).click();
    await expect(page.locator(".workflow-artifact-preview")).toContainText("当前来源：report_id");
    await page.keyboard.press("Escape");
  }
});

test("unbound or contradictory historical artifacts cannot stand in for a final report", async ({ page }) => {
  for (const patch of [
    { report_status: undefined, result_artifact_id: undefined },
    { result_artifact_id: "mid" },
    { artifact: { ...artifact, project_id: "different_project" } },
    ...[{ artifact_role: "intermediate" }, { run_id: "other_run" }, { status: "completed" },
      { result_artifact_id: "wrong_id" }, { producer: "literature_search" }].map(fields => ({
      artifact: { ...artifact, content_json: JSON.stringify({ ...report, ...fields }) },
    })),
    { steps: steps.filter(step => step.tool !== "save_artifact") },
    { steps: steps.map(step => ({ ...step, metrics: {} })) },
  ]) {
    const { panel } = await prepare(page, { ...terminal, ...patch });
    await expect(panel.getByTestId("agent-report")).toContainText("未知");
    await expect(panel.getByTestId("agent-report")).not.toContainText("report.md");
    await page.unrouteAll();
    await page.evaluate(() => window.sessionStorage.clear());
    await page.goto("about:blank");
  }
});

test("decision metrics show independent works, conflicts and missing conditions without certifying legacy runs", async ({ page }) => {
  for (const fields of [
    { gap_evidence_paper_count: 2, experiment_status: "ready" },
    { independent_work_count: 1, conflicted_gap_group_count: 1, missing_execution_fields: ["sample_size", "seed"], experiment_status: "partial" },
  ]) {
    const summary = { ...metrics, ...fields };
    const updatedSteps = steps.map(step => step.tool !== "research_decision" ? step : { ...step, metrics: fields });
    const result = { ...report, summary_metrics: summary, plan: { steps: updatedSteps } };
    const { panel } = await prepare(page, {
      ...terminal, steps: updatedSteps, summary_metrics: summary,
      artifact: { ...artifact, content_json: JSON.stringify(result) },
    });
    if (fields.experiment_status === "ready") {
      await expect(panel.getByTestId("agent-experiment")).toContainText("待核对");
      await expect(panel).toContainText("独立作品数待核对");
    } else {
      await expect(panel).toContainText("独立作品 1");
      await expect(panel).toContainText("冲突证据 1 组");
      await expect(panel).toContainText("待补：样本量、随机种子");
    }
    await page.unrouteAll();
    await page.evaluate(() => window.sessionStorage.clear());
    await page.goto("about:blank");
  }
});

test("an older in-flight status cannot overwrite cancellation or restart polling", async ({ page }) => {
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  let polls = 0;
  await page.route(`**/agent/runs/${runId}`, async route => {
    polls++;
    await pending;
    await route.fulfill({ json: running });
  });
  await page.route(`**/agent/runs/${runId}/cancel`, route => route.fulfill({
    json: { ...running, status: "cancelled", report_status: "missing", run_status_summary: "cancelled" },
  }));
  const { panel } = await prepare(page, running);
  await expect.poll(() => polls).toBe(1);
  await panel.getByRole("button", { name: "取消运行" }).click();
  await expect(panel.locator(".run-status.cancelled")).toBeVisible();
  release();
  await page.waitForTimeout(1700);
  await expect(panel.locator(".run-status.cancelled")).toBeVisible();
  await expect(panel.getByTestId("agent-report")).toContainText("未生成");
  expect(polls).toBe(1);
});

test("agent search diagnostics use observed queries, not task text or the plan, across reload", async ({ page }) => {
  const trace = {
    query: "image super-resolution hallucination", queries: ["image super-resolution hallucination", "restoration assessment"],
    sources: ["arxiv", "openalex"], status: "partial", reason: "部分来源不可用",
    matched_concepts: ["super-resolution"], missing_concepts: ["hallucination"], fallback_reason: "",
  };
  const observed = steps.map(step => {
    if (step.tool === "literature_search") return { ...step, metrics: { tool_result_status: "partial", search_trace: trace } };
    if (step.tool === "direction_review") return {
      ...step, status: "done", metrics: { tool_result_status: "success", search_trace: {
        ...trace, query: "restoration", queries: ["restoration"], status: "ok", reason: "",
        fallback_reason: "任务未指定研究主题，使用项目关键词。", matched_concepts: ["restoration"], missing_concepts: [],
      } },
    };
    return step;
  });
  const result = { ...terminal, steps: observed };
  await page.route(`**/agent/runs/${runId}`, route => route.fulfill({ json: result }));
  const { panel, executions } = await prepare(page, result);
  for (const reload of [false, true]) {
    if (reload) await page.reload();
    const search = panel.getByLabel("文献检索记录");
    await expect(search).toContainText("主检索式：image super-resolution hallucination");
    await expect(search).toContainText("arXiv、OpenAlex");
    await expect(search).toContainText("部分来源不可用");
    await expect(search).toContainText("命中概念：super-resolution");
    await expect(search).toContainText("缺失概念：hallucination");
    await expect(search).toContainText("本轮任务");
    await expect(search).not.toContainText("请根据我的研究方向");
    await search.locator("summary").click();
    await expect(search.getByText("restoration assessment", { exact: true })).toBeVisible();
    const review = panel.getByLabel("方向精读检索记录");
    await expect(review).toContainText("回退原因：任务未指定研究主题，使用项目关键词。");
    await expect(review).toContainText("缺失概念：无");
  }
  expect(executions()).toBe(1);
});

test("agent search diagnostics distinguish failed, blocked, empty and unrecorded requests", async ({ page }) => {
  for (const [status, expected] of [
    ["failed", "检索失败"], ["blocked", "未发起检索"], ["empty", "未命中"], ["legacy", "未记录检索明细"],
  ]) {
    const trace = {
      query: "private /Users/test/private.pdf", queries: ["api_key=secret_demo"], sources: ["arxiv", "hidden-id"],
      status, reason: status === "blocked" ? "请明确检索主题" : "", fallback_reason: "",
      matched_concepts: [], missing_concepts: ["token=secret_demo"],
    };
    const observed = steps.map(step => step.tool !== "literature_search" ? step : {
      ...step, status: status === "failed" ? "failed" : "partial",
      metrics: {
        tool_result_status: status === "failed" ? "fatal_error" : "partial", paper_count: 0,
        search_trace: status === "legacy" ? undefined : trace,
      },
    });
    const { panel } = await prepare(page, { ...terminal, steps: observed });
    const row = panel.locator(".agent-plan-row").filter({ hasText: "literature_search" });
    await expect(row).toContainText(expected);
    await expect(row).not.toContainText(/private\.pdf|secret_demo|hidden-id/);
    if (status === "failed" || status === "blocked") await expect(row).not.toContainText(/未命中|返回 0 篇|命中概念/);
    if (status === "blocked") await expect(row).toContainText("请明确检索主题");
    await page.unrouteAll();
    await page.evaluate(() => window.sessionStorage.clear());
    await page.goto("about:blank");
  }
});

const firstAttempt = {
  step_id: "literature_search", kind: "initial", query: "SwinIR Set5 x4 PSNR SSIM",
  sources: ["arxiv"], max_results: 6, reason: "当前任务", status: "partial",
  covered: ["PSNR"], missing: ["SSIM"], conflicts: [], gained: ["PSNR"], work_count: 1,
  evidence_level: "abstract", revision_id: "", stop_reason: "",
};
const supplement = {
  ...firstAttempt, step_id: "search-2", kind: "supplement", query: "SwinIR Set5 x4 SSIM",
  reason: "初检缺少 SSIM", revision_id: "rev2", covered: ["PSNR", "SSIM"], missing: [],
  gained: ["SSIM"], stop_reason: "已覆盖请求指标",
};
const revision = {
  revision_id: "rev2", trigger: "evidence_gap", accepted: true, applied: true, executed: true, reasons: [],
};
const modelRun = {
  ...terminal, execution_mode: "bounded_observe_reason_act", action_mode: "model",
  search_history: [firstAttempt, supplement], plan_revisions: [revision],
  stop_reason: "已完成授权步骤",
};

test("search rounds show the actual change, gain, revision and stop on execute and reload", async ({ page }) => {
  await page.route(`**/agent/runs/${runId}`, route => route.fulfill({ json: modelRun }));
  const { panel, executions } = await prepare(page, modelRun);
  for (const reload of [false, true]) {
    if (reload) await page.reload();
    const history = panel.getByLabel("检索与决策记录");
    await expect(history).toContainText("模型决策");
    await expect(history.getByLabel("第 1 次检索")).toContainText("首检");
    await expect(history.getByLabel("第 1 次检索")).toContainText("SwinIR Set5 x4 PSNR SSIM");
    const second = history.getByLabel("第 2 次检索");
    await expect(second).toContainText("补检");
    await expect(second).toContainText("SwinIR Set5 x4 SSIM");
    await expect(second).toContainText("初检缺少 SSIM");
    await expect(second).toContainText("新增覆盖：SSIM");
    await expect(second).toContainText("仍缺：无");
    await expect(second).toContainText("arXiv · 上限 6 篇");
    await expect(second).toContainText("证据层级：摘要");
    await expect(history).toContainText("覆盖不等于事实已核验");
    await expect(history).toContainText("修订 1：已采纳，已应用，首步已执行");
    await expect(history).toContainText("已覆盖请求指标");
    await expect(history).toContainText("停止原因：已完成授权步骤");
    await expect(panel.getByTestId("agent-experiment")).toHaveText("实验就绪：未执行");
  }
  expect(executions()).toBe(1);
});

test("no gain, unresolved conflicts, rejected and unexecuted revisions are not success", async ({ page }) => {
  const { panel } = await prepare(page, {
    ...modelRun, action_mode: "fallback", execution_mode: "deterministic_tool_graph",
    search_history: [firstAttempt, {
      ...supplement, kind: "retry", gained: [], missing: ["SSIM"], conflicts: ["PSNR"], covered: [],
      reason: "来源超时", stop_reason: "没有新证据",
    }],
    plan_revisions: [
      { ...revision, revision_id: "rev1", accepted: false, applied: false, executed: false, reasons: ["revision_has_no_effect"] },
      { ...revision, executed: false },
    ],
    stop_reason: "max_steps budget reached",
  });
  const history = panel.getByLabel("检索与决策记录");
  await expect(history).toContainText("回退至本地固定流程");
  const retry = history.getByLabel("第 2 次检索");
  await expect(retry).toContainText("重试");
  await expect(retry).toContainText("新增覆盖：无");
  await expect(retry).toContainText("仍缺：SSIM");
  await expect(retry).toContainText("冲突：PSNR");
  await expect(retry).toContainText("没有新证据");
  await expect(history).toContainText("修订 1：未采纳");
  await expect(history).toContainText("修订未改变计划");
  await expect(history).toContainText("修订 2：已采纳，已应用，首步未执行");
  await expect(history).not.toContainText("首步已执行");
  await expect(history).toContainText("步骤预算已耗尽");
});

test("empty supplement preserves the original unresolved facts and zero gain", async ({ page }) => {
  const { panel } = await prepare(page, {
    ...modelRun,
    search_history: [firstAttempt, {
      ...supplement, status: "blocked", work_count: 0, covered: ["PSNR"], missing: ["SSIM"],
      gained: [], stop_reason: "无新增证据",
    }],
  });
  const follow = panel.getByLabel("第 2 次检索");
  await expect(follow).toContainText("新增覆盖：无");
  await expect(follow).toContainText("已覆盖：PSNR");
  await expect(follow).toContainText("仍缺：SSIM");
  await expect(follow).toContainText("无新增证据");
});

test("missing or unsafe search audit is never inferred from tool calls or reported as verified", async ({ page }) => {
  const { panel } = await prepare(page, {
    ...terminal, execution_mode: "deterministic_tool_graph", action_mode: "local",
    search_history: [{ ...firstAttempt, status: "retryable_error", query: "/private/query",
      reason: "token=secret_demo", missing: ["api_key=secret_demo"], sources: ["private_host"],
      gained: ["SSIM"], conflicts: [], stop_reason: "token=secret_demo" }],
    stop_reason: "token=secret_demo",
    plan_revisions: [{ ...revision, accepted: false, reasons: ["token=secret_demo"] }],
  });
  const history = panel.getByLabel("检索与决策记录");
  await expect(history).toContainText("本地固定流程");
  await expect(history).toContainText("可重试错误");
  await expect(history).not.toContainText(/新增覆盖|首步已执行|secret_demo|private_host|private\/query|模型决策/);
});

test("refresh of a running task follows only its own plan; a replaced plan is never restored", async ({ page }) => {
  let polls = 0;
  let mismatch = false;
  await page.route(`**/agent/runs/${runId}`, async route => {
    polls++;
    await route.fulfill({ json: mismatch ? { ...running, plan_artifact_id: "other_plan" } : polls > 2 ? terminal : running });
  });
  const { panel, executions } = await prepare(page, running);
  await expect.poll(() => polls).toBe(1);
  await page.reload();
  await expect(panel.locator(".run-status.running")).toBeVisible();
  await expect(panel.getByTestId("agent-report")).toHaveText("最终报告：report.md");
  expect(polls).toBe(3);
  mismatch = true;
  await page.reload();
  await expect.poll(() => polls).toBe(4);
  await expect(panel.getByRole("button", { name: "生成计划", exact: true })).toBeEnabled();
  await expect(panel.locator(".desk-run-id")).toHaveCount(0);
  await expect(panel.getByTestId("agent-report")).toHaveCount(0);
  await page.waitForTimeout(1700);
  expect(polls).toBe(4);
  expect(executions()).toBe(1);
});
