import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";

const API_BASE_URL = "http://127.0.0.1:18010";
const acceptanceRoot =
  process.env.SCHOLARFLOW_ACCEPTANCE_ROOT ??
  "/private/tmp/scholarflow-real-backend-e2e";

test("real FastAPI closes project, PDF, Paper Card, RAG refusal and blocked Experiment loop", async ({
  page,
}) => {
  await mkdir(acceptanceRoot, { recursive: true });
  const pdfPath = path.join(acceptanceRoot, "verified-paper.pdf");
  await writeFile(pdfPath, buildResearchPdf());

  const coreApiResponses: Array<{ method: string; path: string; status: number }> = [];
  page.on("response", (response) => {
    const url = new URL(response.url());
    if (url.origin === API_BASE_URL) {
      coreApiResponses.push({
        method: response.request().method(),
        path: url.pathname,
        status: response.status(),
      });
    }
  });

  await page.goto("/#new-project");
  await expect(page.getByRole("heading", { name: "新建科研项目" })).toBeVisible();
  await expect(page.getByText("API 在线", { exact: true })).toBeVisible();

  await page.getByPlaceholder("例如：多模态大模型在视觉问答证据真实性研究").fill(
    "真实后端最终验收",
  );
  await page.getByPlaceholder("输入关键词，多个关键词请用英文逗号分隔").fill(
    "object hallucination vision language model evidence faithfulness",
  );
  await page.getByRole("button", { name: "创建项目" }).click();
  await expect(page.getByRole("heading", { name: "论文表格 · Literature Search" })).toBeVisible();

  const queryInput = page.getByLabel("论文检索关键词");
  await queryInput.fill(
    "object hallucination vision language model evidence faithfulness",
  );
  const literatureResponsePromise = page.waitForResponse(
    (response) =>
      response.url().includes("/literature/search") &&
      response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "重新检索" }).click();
  const literatureResponse = await literatureResponsePromise;
  expect(literatureResponse.status()).toBe(200);
  const literaturePayload = (await literatureResponse.json()) as {
    papers: Array<{ id: string; title: string; source: string }>;
  };
  // Ten titles, two also returned by a second index within the twelve-record limit.
  expect(literaturePayload.papers).toHaveLength(12);
  expect(new Set(literaturePayload.papers.map(p => p.id)).size).toBe(12);
  expect(new Set(literaturePayload.papers.map(p => p.title)).size).toBe(10);
  expect(literaturePayload.papers.filter(p => p.source === "openalex")).toHaveLength(2);
  await expect(page.locator(".product-paper-table tbody tr")).toHaveCount(12);
  for (const paper of literaturePayload.papers) {
    await expect(
      page.locator(".product-paper-table tbody tr")
        .filter({ has: page.getByText(paper.source, { exact: true }) })
        .getByText(paper.title, { exact: true }),
    ).toBeVisible();
  }

  await page.goto("/#paper-reader");
  await expect(
    page.locator(".reader-title-row").getByText(literaturePayload.papers[0].title, { exact: false }),
  ).toBeVisible();
  await page.getByText("补充正文证据", { exact: true }).click();
  await page.locator('input[type="file"][accept*="pdf"]').setInputFiles(pdfPath);
  await expect(page.getByText(/PDF 已解析 \d+ 页/)).toBeVisible({ timeout: 30_000 });
  await expect(
    page.getByLabel("paper card evidence summary").getByText("已验证 PDF 全文", { exact: true }).first(),
  ).toBeVisible();
  await expect(page.getByText("12/12 已生成", { exact: true })).toBeVisible();

  const abstract = page.getByLabel("paper abstract", { exact: true });
  await expect(abstract).toContainText("英文原文");
  await expect(abstract).toContainText("未翻译");
  await expect(abstract).toContainText("does not turn correlation into causation");
  await page.locator(".paper-reader-toc-item").nth(5).click();
  const math = page.locator("#paper-reader-section-6");
  await expect(math).toContainText("未定位到可核验公式");
  await expect(math).not.toContainText("多智能体");
  const sources = math.getByLabel("section sources", { exact: true });
  await sources.locator("summary").click();
  await expect(sources).toContainText("pdf.full_text · method · p.2");
  await expect(sources).toContainText("We introduce a novel loss function and prove a new theorem about reconstruction error.");

  await page.reload();
  await expect(
    page.locator(".reader-title-row").getByText(literaturePayload.papers[0].title, { exact: false }),
  ).toBeVisible();
  await expect(
    page.getByLabel("paper card evidence summary").getByText("已验证 PDF 全文", { exact: true }).first(),
  ).toBeVisible();
  await expect(page.getByText("12/12 已生成", { exact: true })).toBeVisible();
  await expect(abstract).toContainText("英文原文");
  await expect(math).toContainText("未定位到可核验公式");
  await sources.locator("summary").click();
  await expect(sources).toContainText("pdf.full_text · method · p.2");

  await page.goto("/#paper-memory");
  const ragQuestion = page.getByLabel("原文 RAG 问题");
  await ragQuestion.fill("Set5 的 PSNR 是多少？");
  const answered = page.waitForResponse(r => r.url().endsWith("/rag-answer") && r.request().method() === "POST");
  await page.getByRole("button", { name: "检索原文并回答" }).click();
  const payload = await (await answered).json();
  const { retrieval } = payload;
  expect(retrieval.fts_candidate_chunks).toBeGreaterThan(0);
  expect(retrieval.matched_concepts.length).toBeGreaterThan(0);
  const explanation = page.getByLabel("rag retrieval explanation");
  await expect(explanation).toContainText(`命中概念：${retrieval.matched_concepts.join("、")}`);
  await expect(explanation).toContainText(`FTS 候选 ${retrieval.fts_candidate_chunks}`);
  await expect(page.locator(".rag-answer-body")).toContainText("Set5 PSNR is 32.4 dB.");
  await expect(page.locator(".rag-answer-body")).not.toContainText("graphics processor");
  await expect(page.getByLabel("rag answer dimensions")).toContainText("事实正确性未评估");
  const excerpt = page.locator(".rag-evidence-card mark").filter({ hasText: "Set5 PSNR is 32.4 dB." });
  await expect(excerpt.first()).toBeVisible();
  await expect(page.locator(".workflow-step", { hasText: "Paper Memory" })).toHaveAttribute("data-status", "partial");
  const claim = payload.claims.find((item: { statement: string }) => item.statement.includes("32.4"));
  expect(claim.verification.status).toBe("supported");
  const id = claim.citation_ids[0];
  expect(claim.quote_spans).toContainEqual(expect.objectContaining({ citation_id: id }));
  const source = payload.citations.find((item: { citation_id: string }) => item.citation_id === id);
  expect(source).toMatchObject({ paper_id: literaturePayload.papers[0].id, page_start: 3 });
  const target = `rag-evidence-${encodeURIComponent(id)}`;
  const jump = page.locator(`.rag-citation-buttons [aria-controls="${target}"]`).first();
  const card = page.locator(`[id="${target}"]`);
  const main = page.locator(".workflow-main");
  for (const width of [1440, 1024, 390, 320]) {
    await page.setViewportSize({ width, height: width > 600 ? 960 : 844 });
    const capture = width === 1440 || width === 390;
    if (capture) {
      await page.locator(".rag-answer-workspace").evaluate(el => {
        const headerBottom = document.querySelector(".workflow-header")!.getBoundingClientRect().bottom;
        document.querySelector(".workflow-main")!.scrollTop += el.getBoundingClientRect().top - Math.max(0, headerBottom) - 12;
      });
      await page.screenshot({ path: path.join(acceptanceRoot, `answer-${width}.png`), animations: "disabled" });
    }
    await jump.press("Enter");
    await expect(card).toBeFocused();
    await expect(card.locator("mark").first()).toHaveText("Set5 PSNR is 32.4 dB.");
    await expect(card.locator("mark").first()).toBeInViewport({ timeout: 2500 });
    if (capture) {
      await page.screenshot({ path: path.join(acceptanceRoot, `citation-${width}.png`), animations: "disabled" });
    }
    const details = card.locator("summary");
    await details.focus();
    const before = await main.evaluate(el => el.scrollTop);
    expect(before).toBeGreaterThan(0);
    await details.press("Enter");
    await expect(card.locator("details")).toHaveAttribute("open", "");
    const after = await main.evaluate(el => el.scrollTop);
    console.log(`Evidence ${width}px: scrollTop ${before} -> ${after}; page ${source.page_start}; ${claim.verification.method}`);
    expect(Math.abs(after - before)).toBeLessThanOrEqual(1);
    const overflow = await page.evaluate(() => [document.documentElement,
      ...document.querySelectorAll(".workflow-main, .workflow-content")].map(el => el.scrollWidth - el.clientWidth));
    expect(Math.max(...overflow), `page overflow at ${width}px`).toBeLessThanOrEqual(1);
    await details.press("Enter");
  }
  await page.setViewportSize({ width: 1440, height: 960 });
  await page.getByRole("button", { name: "展开工作流侧栏" }).click();

  await page.getByLabel("用户问题").fill("object hallucination baseline");
  await page.getByRole("button", { name: "检索记忆并回答" }).click();
  const memoryPanel = page.getByLabel("memory answer", { exact: true });
  await expect(memoryPanel.getByLabel("memory synthesized claims")).toContainText("Baseline B");
  await expect(memoryPanel).toContainText(/原文命中 [1-9]\d* 段/);
  const counts = await memoryPanel.locator(".memory-stat-grid").innerText();
  await page.reload();
  await expect(memoryPanel.locator(".memory-stat-grid")).toHaveText(counts, { useInnerText: true });
  await expect(memoryPanel.getByLabel("memory synthesized claims")).toContainText("Baseline B");
  await expect(excerpt.first()).toHaveText("Set5 PSNR is 32.4 dB.");
  await expect(explanation).toContainText(`命中概念：${retrieval.matched_concepts.join("、")}`);
  await explanation.locator("summary").click();
  await expect(explanation.locator("details code")).toHaveText(retrieval.fts_query);
  await expect(page.getByLabel("rag answer dimensions")).toContainText("主张忠实性100%");

  await ragQuestion.fill("What is the orbital period of a planet in the Kepler-999 system?");
  await page.getByRole("button", { name: "检索原文并回答" }).click();
  await expect(page.getByRole("heading", { name: "当前原文索引无法可靠回答" })).toBeVisible();

  await page.goto("/#experiment-planner");
  await page.getByLabel("实验目标").fill(
    "Use Dataset Z with Baseline Q and Metric Omega while excluding Dataset A.",
  );
  await page.getByRole("button", { name: "生成实验计划" }).click();
  const experimentStatus = page.locator(".experiment-status-badge");
  await expect(experimentStatus).toHaveAttribute("data-status", "blocked");

  await page.goto("/#new-project");
  await page.getByPlaceholder("例如：多模态大模型在视觉问答证据真实性研究").fill(
    "真实后端隔离项目",
  );
  await page.getByPlaceholder("输入关键词，多个关键词请用英文逗号分隔").fill(
    "unrelated project isolation",
  );
  await page.getByRole("button", { name: "创建项目" }).click();
  await expect(page.locator(".product-paper-table tbody tr")).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "本次没有可展示论文" })).toBeVisible();

  await page.getByLabel("项目").selectOption({ label: "真实后端最终验收" });
  await expect(page.locator(".product-paper-table tbody tr")).toHaveCount(12);

  expect(coreApiResponses.some((item) => item.path === "/projects" && item.method === "POST" && item.status === 201)).toBe(true);
  expect(coreApiResponses.some((item) => item.path.includes("/literature/search") && item.status === 200)).toBe(true);
  expect(coreApiResponses.some((item) => item.path.includes("/full-text") && item.status === 200)).toBe(true);
  expect(coreApiResponses.some((item) => item.path.includes("/rag-answer") && item.status === 201)).toBe(true);
  expect(coreApiResponses.some((item) => item.path.includes("/research-memory/query") && item.status < 300)).toBe(true);
  expect(coreApiResponses.some((item) => item.path.includes("/research-decisions") && item.status === 201)).toBe(true);
});

test("real worker publishes one bound Agent report and reload does not replay it", async ({ page, request }) => {
  const projectResponse = await request.post(`${API_BASE_URL}/projects`, { data: {
    title: "Agent report consistency", keyword: "object hallucination evidence faithfulness",
  } });
  expect(projectResponse.status()).toBe(201);
  const project = await projectResponse.json();
  await page.goto("/#dashboard");
  await page.getByLabel("项目", { exact: true }).selectOption(project.id);
  const panel = page.locator(".agent-run-panel");
  await panel.getByRole("textbox", { name: "任务" }).fill("Review object hallucination evidence faithfulness.");
  const planned = page.waitForResponse(response => response.url() === `${API_BASE_URL}/agent/plan`);
  await panel.getByRole("button", { name: "生成计划", exact: true }).click();
  const plan = await (await planned).json();
  const runUrl = `${API_BASE_URL}/agent/runs/${plan.run_id}`;
  let executions = 0;
  let polls = 0;
  page.on("request", req => {
    if (req.url() === runUrl && req.method() === "GET") polls++;
    if (req.url() === runUrl + "/execute" && req.method() === "POST") executions++;
  });
  await panel.getByRole("button", { name: "确认执行", exact: true }).click();
  await expect(panel.getByTestId("agent-run-current-tool")).toContainText("最终状态：", { timeout: 45000 });
  const status = await (await request.get(runUrl)).json();
  expect(status).toMatchObject({
    run_id: plan.run_id, project_id: project.id, plan_artifact_id: plan.artifact.id, report_status: "final",
  });
  expect(status.artifact.id).toBe(status.result_artifact_id);
  expect(status.artifact_refs).not.toContainEqual(expect.objectContaining({ id: status.artifact.id }));
  const report = JSON.parse(status.artifact.content_json);
  expect(report).toMatchObject({
    run_id: plan.run_id, project_id: project.id, status: status.status, producer: "save_artifact",
    artifact_role: "final_report", result_artifact_id: status.result_artifact_id,
    summary_metrics: status.summary_metrics, plan: { steps: status.steps },
  });
  expect(status.artifact.content_markdown).toContain(`Status: ${status.status}`);
  const database = process.env.SCHOLARFLOW_DB_PATH ?? path.join(acceptanceRoot, "scholarflow.sqlite3");
  const stored = JSON.parse(execFileSync("../../.venv/bin/python", [
    "e2e/real_backend_harness.py", "report", database, plan.run_id,
  ], { encoding: "utf8" }));
  expect(stored).toEqual({
    project_id: project.id, status: status.status, result_artifact_id: status.artifact.id,
    content_markdown: status.artifact.content_markdown,
  });
  const usage = status.budget_usage;
  expect(usage).toMatchObject({
    ...report.bounded_agent.budgets, steps_executed: report.bounded_agent.steps_executed,
    runtime_seconds_used: report.bounded_agent.runtime_seconds_used,
  });
  const tools = `工具 ${usage.steps_executed} / ${usage.max_steps}`;
  expect(stored.content_markdown).toContain(tools);
  const { evidence_status, experiment_status } = status.summary_metrics;
  expect(status.summary_metrics.independent_work_count).toBe(0);
  expect(status.summary_metrics.conflicted_gap_group_count).toBe(0);
  expect(status.summary_metrics.missing_execution_fields).toContain("anchor");
  expect(report.tool_outputs.research_decision.missing_execution_fields).toEqual(status.summary_metrics.missing_execution_fields);
  expect(status.artifact.content_markdown).toContain("Missing execution fields: anchor");
  expect(status.artifact.content_markdown).toContain(`Evidence: ${evidence_status} · Experiment readiness: ${experiment_status}`);
  const beforeReload = polls;
  const search = report.tool_outputs.literature_search.search_trace;
  expect(search.query).toMatch(/hallucination/i);
  expect(search.queries.length).toBeGreaterThan(0);
  expect(status.action_mode).toBe("local");
  expect(status.search_history).toMatchObject([{ kind: "initial", query: search.query }]);
  expect(status.plan_revisions).toEqual([]);
  for (const reload of [false, true]) {
    if (reload) await page.reload();
    await expect(panel.getByTestId("agent-report")).toHaveText(`最终报告：${status.artifact.title}`);
    await expect(panel.locator(".run-status")).toHaveText(status.status);
    await expect(panel.getByTestId("agent-evidence")).toContainText(evidence_status);
    await expect(panel.getByTestId("agent-experiment")).toContainText(experiment_status);
    const history = panel.getByLabel("检索与决策记录");
    await expect(history.getByLabel("执行预算")).toContainText(tools);
    const downloading = page.waitForEvent("download");
    await panel.getByRole("button", { name: "下载最终报告", exact: true }).click();
    const download = await downloading;
    expect(await readFile(await download.path())).toEqual(Buffer.from(stored.content_markdown));
    await expect(history).toContainText("本地固定流程");
    await expect(history.getByLabel("第 1 次检索")).toContainText(search.query);
    await expect(history).not.toContainText("模型决策");
    const trace = panel.getByLabel("文献检索记录");
    await expect(trace).toContainText(`主检索式：${search.query}`);
    await expect(trace).toContainText("arXiv、OpenAlex");
    await trace.locator("summary").click();
    await expect(trace.locator("li")).toHaveText(search.queries);
    await expect(panel.locator(".agent-plan-row")).toHaveCount(status.steps.length);
    for (const [index, step] of status.steps.entries()) {
      await expect(panel.locator(".agent-plan-row").nth(index)).toContainText(`${step.tool} · ${step.status}`);
    }
  }
  await page.waitForTimeout(1700);
  expect(polls).toBe(beforeReload + 1);
  expect(executions).toBe(1);
});

test("project conditions are checked against a parsed PDF and revocation survives reload", async ({ page, request }) => {
  const project = await (await request.post(`${API_BASE_URL}/projects`, {
    data: { title: "Execution conditions round trip", keyword: "object hallucination" },
  })).json();
  const base = `${API_BASE_URL}/projects/${project.id}`;
  const literature = await request.post(`${base}/literature/search`, {
    data: { query: "object hallucination vision language model evidence faithfulness", sources: ["arxiv"] },
  });
  const [paper] = (await literature.json()).papers;
  const upload = await request.post(`${base}/papers/${paper.id}/full-text`, {
    headers: { "Content-Type": "application/pdf" }, data: buildResearchPdf(true),
  });
  expect(upload.status()).toBe(200);
  const before = await (await request.post(`${base}/research-decisions`, { data: {} })).json();
  expect(before.experiment.status, JSON.stringify(before.experiment.unblock_suggestions)).toBe("partial");
  expect(before.experiment.anchor_paper_id).toBe(paper.id);
  expect(await (await request.get(`${base}/execution-conditions`)).json()).toEqual({});
  await page.goto("/#dashboard");
  await page.getByLabel("项目", { exact: true }).selectOption(project.id);
  await page.goto("/#experiment-planner");
  const badge = page.locator(".experiment-status-badge");
  await expect(badge).toHaveAttribute("data-status", "partial");
  await expect(page.getByLabel("实验目标")).toHaveValue("");
  const editor = page.getByText("录入项目执行条件", { exact: true });
  await editor.click();
  const form = page.getByRole("form", { name: "项目执行条件" });
  await form.getByLabel("访问方式").selectOption("code");
  await form.getByLabel("访问状态").selectOption("verified");
  for (const [key, value] of Object.entries({
    核验依据: "local smoke test passed: revision 8f3a2d1", 模型版本: "LLaVA-1.5",
    样本量: "500", 随机种子: "0", 运行协议: "python evaluate.py --seed 0",
    设备与算力: "1x A100 40GB", 资源预算: "8 GPU-hours",
    成功阈值: "accuracy >= 85%", 停止阈值: "stop after 8 GPU-hours",
  })) await form.getByLabel(key).fill(value);
  const save = form.getByRole("button", { name: "保存并重新评估" });
  async function saveAndRead() {
    const done = page.waitForResponse(r => r.url() === base + "/research-decisions" && r.request().method() === "POST");
    await save.click();
    const response = await done;
    expect(response.status()).toBe(201);
    return (await response.json()).experiment;
  }
  const complete = await saveAndRead();
  expect(complete.status, JSON.stringify(complete.unblock_suggestions)).toBe("ready");
  await expect(badge).toHaveAttribute("data-status", "ready");
  await page.reload();
  await expect(badge).toHaveAttribute("data-status", "ready");
  await editor.click();
  await expect(form.getByLabel("随机种子")).toHaveValue("0");
  await form.getByLabel("访问状态").selectOption("unavailable");
  const revoked = await saveAndRead();
  expect(revoked.status).toBe("partial");
  expect(revoked.execution_details.code_or_api.status).toBe("unavailable");
  await page.reload();
  await expect(badge).toHaveAttribute("data-status", "partial");
  await expect(page.locator(".experiment-check-list")).toContainText("不可用");
});

function buildResearchPdf(withAnchor = false): Buffer {
  const pageTexts = [
    [
      "Abstract",
      "This paper studies evidence grounded object hallucination evaluation in vision language models.",
      "Introduction",
      "Grounded Method improves citation precision by 10% on Dataset A compared with Baseline B.",
      "Method X does not reduce hallucination rate on Dataset A.",
      "The reported association is correlated with retrieval quality and does not establish causation.",
    ],
    [
      "Method",
      "Grounded Method aligns visual objects with directly locatable evidence before answering.",
      "To reproduce our workflow, run convolution on the input.",
      "We introduce a novel loss function and prove a new theorem about reconstruction error.",
      "Experiments",
      ...(withAnchor ? [
        "We evaluate our method on POPE and COCO datasets.",
        "Evaluation metrics include CHAIRs, CHAIRi, and accuracy.",
        "Baselines include LLaVA, VCD, and ICD.",
        "We show that our method improves accuracy over LLaVA.",
      ] : []),
      "We evaluate Dataset A with Baseline B, citation precision, hallucination rate, and three random seeds.",
      "Ten percent is reported as a relative percentage and not as ten percentage points.",
      "Higher citation precision is better while lower hallucination rate is better.",
    ],
    [
      "Results",
      "Set5 PSNR is 32.4 dB.",
      "We implement all algorithms using a single graphics processor with no test-time augmentation.",
      "Grounded Method improves citation precision by 10% on Dataset A compared with Baseline B.",
      "Method X does not reduce hallucination rate on Dataset A.",
      "Limitations",
      "The evaluation may improve evidence faithfulness under the tested conditions but cannot prove general causality.",
      "Conclusion",
      "All claims remain conditional on Dataset A, Baseline B, and the documented evaluation protocol.",
    ],
  ].map((lines, pageIndex) => {
    const repeated = Array.from({ length: 22 }, (_, index) =>
      `Page ${pageIndex + 1} evidence note ${index + 1}: Dataset A, Baseline B, citation precision, object hallucination, and evidence faithfulness remain explicitly documented.`,
    );
    return [...lines, ...repeated];
  });

  const objects: string[] = [];
  objects[1] = "<< /Type /Catalog /Pages 2 0 R >>";
  objects[2] = "<< /Type /Pages /Kids [3 0 R 5 0 R 7 0 R] /Count 3 >>";
  for (let pageIndex = 0; pageIndex < 3; pageIndex += 1) {
    const pageObject = 3 + pageIndex * 2;
    const streamObject = pageObject + 1;
    objects[pageObject] =
      `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] ` +
      `/Resources << /Font << /F1 9 0 R >> >> /Contents ${streamObject} 0 R >>`;
    const stream = pageTexts[pageIndex]
      .map((line, index) => {
        const escaped = line.replaceAll("\\", "\\\\").replaceAll("(", "\\(").replaceAll(")", "\\)");
        return `BT /F1 9 Tf 36 ${760 - index * 24} Td (${escaped}) Tj ET`;
      })
      .join("\n");
    objects[streamObject] =
      `<< /Length ${Buffer.byteLength(stream, "utf8")} >>\nstream\n${stream}\nendstream`;
  }
  objects[9] = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>";

  let pdf = "%PDF-1.4\n";
  const offsets: number[] = [0];
  for (let index = 1; index < objects.length; index += 1) {
    offsets[index] = Buffer.byteLength(pdf, "utf8");
    pdf += `${index} 0 obj\n${objects[index]}\nendobj\n`;
  }
  const xrefOffset = Buffer.byteLength(pdf, "utf8");
  pdf += `xref\n0 ${objects.length}\n`;
  pdf += "0000000000 65535 f \n";
  for (let index = 1; index < objects.length; index += 1) {
    pdf += `${String(offsets[index]).padStart(10, "0")} 00000 n \n`;
  }
  pdf +=
    `trailer\n<< /Size ${objects.length} /Root 1 0 R >>\n` +
    `startxref\n${xrefOffset}\n%%EOF\n`;
  return Buffer.from(pdf, "utf8");
}
