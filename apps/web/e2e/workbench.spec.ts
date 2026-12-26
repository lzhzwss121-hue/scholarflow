import { expect, test, type Page } from "@playwright/test";

const created = "2026-08-01T00:00:00Z";
const title = "面向图像复原的证据核验 · " + "EvidenceGroundedRestoration".repeat(5);
const project = {
  id: "reading", title, field: "图像复原", keyword: "super resolution", stage: "api",
  workflow: "survey-to-experiment", created_at: created, updated_at: created,
};
const demo = { ...project, id: "local-bootstrap", title: "Demo", stage: "seed", workflow: "demo-preview" };
const second = { ...project, id: "fresh", keyword: "", title: "另一个空项目" };
const paper = {
  id: "wide", project_id: project.id, title, authors: "A Author", abstract: "Restoration benchmark",
  year: "2026", type: "Benchmark", venue: "Fixture", source: "arxiv",
  url: "https://doi.org/10.5555/" + "restoration".repeat(12), priority: "High", relation: "benchmark",
  code: "", relevance_score: 1, created_at: created,
};

async function workspace(page: Page) {
  await page.route("**/health", route => route.fulfill({ json: { status: "ok" } }));
  await page.route("**/projects", route => route.fulfill({ json: [project, second, demo] }));
  await page.route("**/projects/*/**", route => {
    const path = new URL(route.request().url()).pathname;
    return route.fulfill({ json: path.endsWith("/latest") ? null :
      path.endsWith("/reading/papers") ? [paper] : [] });
  });
}

async function assertFits(page: Page) {
  const size = await page.evaluate(() =>
    [document.documentElement, ...document.querySelectorAll(".workflow-main, .workflow-content")]
      .map(el => [el.className, el.scrollWidth - el.clientWidth]));
  expect(size.filter(([, overflow]) => Number(overflow) > 1)).toEqual([]);
}

test("a delayed artifact and a previous query cannot follow a project change", async ({ page }) => {
  await workspace(page);
  const artifact = { id: "old", project_id: project.id, title: "unrelated.md", kind: "markdown",
    markdown_bytes: 15, json_bytes: 0, created_at: created, updated_at: created };
  await page.route("**/projects/reading/artifacts/summary", route => route.fulfill({ json: [artifact] }));
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/artifacts/old", async route => {
    await pending;
    await route.fulfill({ json: { ...artifact, content_markdown: "OLD PROJECT ONLY", content_json: "" } });
  });
  await page.goto("/#dashboard");
  const trace = page.locator(".workflow-trace-button");
  await trace.click();
  const requested = page.waitForRequest("**/artifacts/old");
  await page.locator(".workflow-artifact-list button").click();
  const req = await requested;
  const settled = Promise.race([
    page.waitForEvent("requestfinished", r => r === req),
    page.waitForEvent("requestfailed", r => r === req),
  ]);
  await page.keyboard.press("Escape");
  await page.getByLabel("项目", { exact: true }).selectOption(second.id);
  await expect(page.locator("#desk-heading")).toHaveText(second.title);
  release();
  await settled;
  await trace.click();
  await expect(page.locator(".workflow-artifact-preview")).not.toContainText("OLD PROJECT ONLY", { timeout: 1500 });
  await expect(page.locator(".workflow-artifact-list button")).toHaveCount(0, { timeout: 1500 });
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: /论文库/ }).click();
  await expect(page.getByLabel("论文检索关键词")).toHaveValue("", { timeout: 1500 });
  await expect(page.locator(".product-paper-table tbody tr")).toHaveCount(0);
});

for (const width of [1440, 1024, 390, 320]) {
  test(`workbench ${width}px keeps wide tables local and returns keyboard focus`, async ({ page }) => {
    await page.setViewportSize({ width, height: 820 });
    await workspace(page);
    await page.goto("/#dashboard");
    await expect(page.locator("#desk-heading")).toHaveText(title);
    await assertFits(page);
    const trace = page.locator(".workflow-trace-button");
    const rail = page.locator(".workflow-rail");
    if (width <= 860) {
      const open = page.getByRole("button", { name: "展开工作流侧栏" });
      await page.keyboard.press("Tab");
      await expect(open).toBeFocused({ timeout: 1500 });
      await page.keyboard.press("Enter");
      await expect(rail.getByRole("button", { name: "折叠工作流侧栏" })).toBeFocused({ timeout: 1500 });
      await page.keyboard.press("Tab");
      await expect(rail.getByLabel("项目", { exact: true })).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(open).toBeFocused();
    } else {
      await expect(rail).toBeInViewport();
    }
    await trace.click();
    const close = page.locator(".workflow-inspector button[aria-label='关闭研究轨迹']");
    await expect(close).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    expect(await page.evaluate(() => !!document.activeElement?.closest(".workflow-inspector"))).toBe(true);
    await close.click();
    await expect(trace).toBeFocused({ timeout: 1500 });
    await page.getByRole("button", { name: /论文库/ }).click();
    await expect(page.locator(".product-paper-table tbody tr")).toHaveCount(1);
    await assertFits(page);
    const table = page.locator(".product-table-wrap");
    expect(await table.evaluate(el => {
      el.scrollLeft = 150;
      return el.scrollWidth <= el.clientWidth || el.scrollLeft > 0;
    })).toBe(true);
    const csv = page.getByRole("button", { name: "导出 CSV" });
    await csv.scrollIntoViewIfNeeded();
    await expect(csv).toBeInViewport({ ratio: 0.95 });
    await csv.click({ trial: true });
  });
}
