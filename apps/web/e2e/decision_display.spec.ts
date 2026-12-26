import { expect, test, type Page } from "@playwright/test";

// Browser boundary only: replay a saved decision, including older, incomplete
// metadata. Source grouping itself is tested on SQLite in test_decision_round_trip.
const work = "doi:10.1234/" + "measurement".repeat(12);
const title = "复现条件对照研究 · " + "EvidenceGrounding".repeat(8);
const sources = ["arxiv", "openalex"].map((paper_source, i) => ({
  work_id: work, paper_id: "record" + i, paper_source, paper_title: title,
  page: "11", snippet_id: "limitation", source: "pdf.full_text", version: "v" + (i + 1),
  conflict: String(i === 1), text: i ? "The restriction was removed." : "Only one object is evaluated.",
}));

async function restore(page: Page, legacy = false) {
  const project = { id: "decision_display", title: "Research conditions", keyword: "evidence" };
  const payload = {
    decision_status: "partial",
    evidence_quality: {
      independent_work_count: 1,
      ...(legacy ? {} : { paper_record_count: 2, corroborated_gap_group_count: 0, conflicted_gap_group_count: 1 }),
    },
    validation: { idea: "复核限制", novelty_risk: "high", feasibility: "one-month" },
    gaps: [{
      id: "g", title, confidence: "low", support_status: "conflicted", kind: "engineering_gap",
      independent_work_count: 1, work_ids: [work], paper_ids: sources.map(s => s.paper_id),
      evidence_refs: sources, conflict_detected: true, novelty_risk: "high", evidence: "版本冲突",
    }],
    experiment: {
      status: "partial", anchor_paper_id: "record0", anchor_paper_title: title,
      claim: title, dataset: "POPE", baseline: "v1", metrics: ["accuracy"],
      execution_details: {
        sample_size: { status: "unknown", value: "", subject: "project", paper_value: "500",
          paper_source: "Table 3", remedy: "填写本次运行的正整数样本量。" },
      },
      goal_alignment: { constraint_groups: [
        { mode: "any_of", terms: ["POPE", "CHAIR"], satisfied_by: ["POPE"], ...(legacy ? {} : { status: "ready" }) },
      ] },
    },
  };
  const artifact = {
    id: "decision_report", title: "experiment_plan.md", project_id: project.id,
    created_at: "2026-07-01", updated_at: "2026-07-01", kind: "markdown",
  };
  await page.route("**/health", route => route.fulfill({ json: { status: "ok" } }));
  await page.route("**/projects", route => route.fulfill({ json: [project] }));
  await page.route("**/artifacts/decision_report", route => route.fulfill({
    json: { ...artifact, content_json: JSON.stringify(payload), content_markdown: "" },
  }));
  await page.route("**/projects/decision_display/**", route => {
    const url = route.request().url();
    return route.fulfill({ json: url.endsWith("/artifacts/summary") ? [artifact]
      : url.endsWith("/latest") ? null : [] });
  });
  await page.goto("/#gap-board");
  await expect(page.locator(".validation-summary")).toContainText("独立作品 1");
}

test("both decision pages distinguish same-work records, conflicts and project inputs", async ({ page }) => {
  await restore(page);
  const counts = page.locator(".validation-summary");
  await expect(counts).toContainText("论文记录 2");
  await expect(counts).toContainText("独立作品全文一致 0 组");
  await expect(counts).toContainText("实验待补：样本量");
  await page.locator(".gap-evidence-details summary").click();
  const refs = page.locator(".gap-evidence-details article");
  await expect(refs).toHaveCount(2);
  for (const ref of await refs.all()) await expect(ref).toContainText(work);
  await expect(refs.last()).toContainText("此证据存在冲突");
  await page.goto("/#experiment-planner");
  const anchors = page.getByRole("article", { name: "research anchors" });
  await expect(anchors).toContainText("论文记录 2");
  await expect(anchors).toContainText("独立作品 1");
  await expect(anchors).toContainText("冲突证据 1 组");
  await expect(page.locator(".constraint-group-list li")).toHaveAttribute("data-status", "ready");
  await expect(page.locator(".experiment-status-badge")).toHaveText("待补执行条件");
  const check = page.locator(".experiment-check-list li");
  await expect(check).toContainText("本项目：未填写");
  await expect(check).toContainText("论文配置：500");
  await expect(check).toContainText("补齐方法：填写本次运行的正整数样本量。");
});

test("missing counters and constraint verdicts are not zero or ready", async ({ page }) => {
  await restore(page, true);
  const counts = page.locator(".validation-summary");
  await expect(counts).toContainText("独立作品全文一致 待核对");
  await expect(counts).toContainText("论文记录 待核对");
  await page.goto("/#experiment-planner");
  const group = page.locator(".constraint-group-list li");
  await expect(group).toHaveAttribute("data-status", "unknown");
  await expect(group).toContainText("待核对");
  await expect(page.getByRole("article", { name: "research anchors" })).toContainText("论文记录 待核对");
});

test("long bilingual titles and DOI stay in the decision reading pane", async ({ page }) => {
  await restore(page);
  for (const screen of ["gap-board", "experiment-planner"]) {
    await page.goto("/#" + screen);
    if (screen === "gap-board") await page.locator(".gap-evidence-details summary").click();
    else await expect(page.locator(".experiment-status-badge")).toBeVisible();
    for (const width of [1440, 1024, 390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      const overflow = await page.locator(".workflow-main").evaluate(main => main.scrollWidth - main.clientWidth);
      expect.soft(overflow, screen + " at " + width).toBeLessThanOrEqual(1);
    }
  }
});
