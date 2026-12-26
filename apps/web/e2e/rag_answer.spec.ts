import { expect, test, type Page } from "@playwright/test";

const project = {
  id: "project_e2e_rag_answer",
  title: "RAG Answer Regression",
  description: "Evidence-grounded answer and citation inspector.",
  keyword: "object hallucination visual grounding",
  field: "Artificial Intelligence",
  language: "zh-CN",
  workflow: "survey-to-experiment",
  stage: "paper-card",
  active_session_id: "session_e2e_rag_answer",
  created_at: "2026-07-18T00:00:00+00:00",
  updated_at: "2026-07-18T00:00:00+00:00",
};

const paper = {
  id: "paper_e2e_rag_answer",
  project_id: project.id,
  title: "Counterfactual Grounding for Object Hallucination",
  authors: "A. Researcher",
  abstract: "Counterfactual grounding binds generated objects to localized visual evidence.",
  year: "2026",
  type: "Method",
  venue: "CVPR",
  source: "arxiv",
  url: "https://arxiv.org/abs/2601.00031",
  pdf_url: "https://arxiv.org/pdf/2601.00031.pdf",
  relation: "Direct object hallucination and grounding match.",
  priority: "High",
  code: "unknown",
  relevance_score: 1.8,
  relevance_quality: "strong",
  matched_terms: ["object hallucination", "visual grounding"],
  created_at: "2026-07-18T00:00:00+00:00",
};

const citation = {
  rank: 1,
  citation_id: `${paper.id}:experiments:p.9:chunk-2`,
  project_id: project.id,
  paper_id: paper.id,
  paper_title: paper.title,
  paper_authors: paper.authors,
  paper_year: paper.year,
  paper_venue: paper.venue,
  paper_url: paper.url,
  chunk_id: "paper_chunk_e2e_rag_answer",
  chunk_index: 2,
  chunk_hash: "e2e-rag-answer-hash",
  source: "pdf.full_text",
  source_origin: "user_uploaded_pdf",
  evidence_level: "full_text",
  section: "experiments",
  page_start: 9,
  page_end: 9,
  text: "On POPE, counterfactual grounding reduces object hallucination rate by 12% while preserving answer accuracy.",
  lexical_score: 0.72,
  vector_score: 0.82,
  hybrid_score: 0.79,
  anchor_coverage: 0.75,
  matched_query_terms: ["object hallucination", "grounding", "对象幻觉"],
  match_strength: "strong",
  match_explanation: "强命中：覆盖 3/4 个问题锚点；关键词分 0.72，向量分 0.82，混合分 0.79；证据来自 PDF/用户全文。",
};

const artifact = {
  id: "artifact_e2e_rag_answer",
  project_id: project.id,
  title: "rag_answer_object-hallucination.md",
  kind: "markdown",
  content_markdown: "# Evidence-grounded RAG Answer",
  content_json: "{}",
  diff: "+ saved grounded RAG answer",
  created_at: "2026-07-18T00:00:00+00:00",
  updated_at: "2026-07-18T00:00:00+00:00",
};

function retrieval(hits = [citation]) {
  return {
    query: "对象幻觉如何被反事实 grounding 缓解？",
    scientific_query: "对象幻觉 反事实 grounding POPE metric",
    answer_constraints: ["只返回证据", "必须可定位"],
    requested_facets: ["dataset", "metric"],
    status: hits.length ? "complete" : "no_reliable_hit",
    retrieval_mode: "hybrid",
    provider: "local",
    embedding_model: "local/hash-embedding-v1",
    embedding_dimensions: 384,
    external_data_transfer: false,
    candidate_chunks: hits.length,
    vector_ready_chunks: hits.length,
    returned_hits: hits.length,
    top_k: 5,
    min_score: 0.18,
    query_anchor_terms: ["object hallucination", "grounding", "counterfactual"],
    rejected_by_relevance_gate: 0,
    score_explanation: "本地模式的混合分由 80% 关键词相关性与 20% hash 向量相似度组成；该分数不是正确率。",
    hits,
    warnings: [],
  };
}

function qualityAssessment(safeRefusal = false) {
  return {
    evaluation_id: safeRefusal ? "rag_eval_refusal" : "rag_eval_grounded",
    quality_status: safeRefusal ? "safe_refusal" : "strong_evidence",
    score: safeRefusal ? null : 96,
    dimensions: {
      traceability: safeRefusal ? null : 1,
      relevance: safeRefusal ? null : 1,
      faithfulness: safeRefusal ? null : 1,
      coverage: safeRefusal ? null : 1,
      correctness: "unknown",
      missing_aspects: [],
      conflict: false,
    },
    metrics: {
      mean_anchor_coverage: 0.97,
      claim_traceability: 1,
      citation_integrity: 1,
      full_text_coverage: safeRefusal ? 0 : 1,
      mean_retrieval_score: safeRefusal ? 0 : 0.79,
      distinct_papers: safeRefusal ? 0 : 1,
      accepted_claims: safeRefusal ? 0 : 1,
      rejected_claims: 0,
    },
    checks: [
      {
        id: "answer_boundary",
        label: "回答边界",
        status: "pass",
        detail: safeRefusal ? "无可靠命中时保持空答案，拒答边界正确。" : "1 条主张进入最终回答。",
        remediation: "",
      },
    ],
    strengths: [
      safeRefusal
        ? "没有可靠证据时未生成答案。"
        : "所有最终主张都能定位到当前响应中的原文引用。",
    ],
    risk_flags: safeRefusal
      ? []
      : ["自动检查不能验证论文结论、因果关系或实验可复现性。"],
    human_review_required: !safeRefusal,
    disclaimer: "该分数只检查证据链，不能替代研究者阅读全文。",
    evaluated_at: "2026-07-18T00:00:00+00:00",
  };
}

async function mockWorkspace(
  page: Page,
  persistedArtifacts: Array<typeof artifact> = [],
) {
  await page.route("**/health", async (route) => {
    await route.fulfill({ json: { status: "ok", service: "scholarflow-api", version: "0.1.0" } });
  });
  await page.route("**/projects", async (route) => {
    await route.fulfill({ json: [project] });
  });
  await page.route(`**/projects/${project.id}/papers`, async (route) => {
    await route.fulfill({ json: [paper] });
  });
  await page.route(`**/projects/${project.id}/paper-cards`, async (route) => {
    await route.fulfill({ json: [] });
  });
  await page.route(`**/projects/${project.id}/direction-review-runs/latest`, route =>
    route.fulfill({ status: 404, json: { detail: "not found" } }),
  );
  await page.route(`**/projects/${project.id}/timeline`, async (route) => {
    await route.fulfill({ json: [] });
  });
  await page.route(`**/projects/${project.id}/artifacts/summary`, async (route) => {
    await route.fulfill({
      json: persistedArtifacts.map((item) => ({
        id: item.id,
        project_id: item.project_id,
        title: item.title,
        kind: item.kind,
        created_at: item.created_at,
        updated_at: item.updated_at,
        markdown_bytes: item.content_markdown.length,
        json_bytes: item.content_json.length,
        markdown_preview: item.content_markdown.slice(0, 120),
        json_schema_version: JSON.parse(item.content_json).schema_version,
      })),
    });
  });
  for (const item of persistedArtifacts) {
    await page.route(`**/artifacts/${item.id}`, async (route) => {
      await route.fulfill({ json: item });
    });
  }
}

test("full-text RAG puts the answer and limits before the audit and links each quote to its evidence", async ({ page }) => {
  await mockWorkspace(page);
  let requestBody: Record<string, unknown> = {};
  await page.route(`**/projects/${project.id}/rag-answer`, async (route) => {
    requestBody = route.request().postDataJSON() as Record<string, unknown>;
    await route.fulfill({
      json: {
        question: "对象幻觉如何被反事实 grounding 缓解？",
        status: "complete",
        answer_kind: "grounded_synthesis",
        answer: `基于当前索引证据，可确认以下内容：\n1. POPE 上对象幻觉率降低 12%。 [${citation.citation_id}]`,
        claims: [
          {
            id: "rag-claim-1",
            statement: citation.text,
            citation_ids: [citation.citation_id],
            quote_spans: [{ citation_id: citation.citation_id, start: 0, end: [...citation.text].length }],
            confidence: "high",
            evidence_level: "full_text",
            verification: {
              status: "supported",
              method: "exact_quote",
              reasons: ["该回答直接摘录引用原文，没有进行释义扩写。"],
              citation_ids: [citation.citation_id],
              provider: "",
              model: "",
              prompt_version: "",
            },
          },
        ],
        unanswered_parts: ["尚未覆盖跨模型复现。"],
        limitations: ["回答只覆盖本次检索返回的索引片段。"],
        retrieval: retrieval(),
        citations: [citation],
        citation_validation: {
          available_citation_ids: [citation.citation_id],
          used_citation_ids: [citation.citation_id],
          rejected_citation_ids: [],
          rejected_claim_count: 0,
        },
        generation_provider: "local",
        generation_model: "extractive-evidence-v1",
        external_data_transfer: false,
        quality_assessment: qualityAssessment(),
        artifact,
        warnings: [],
      },
    });
  });

  await page.goto("/#paper-memory");
  await page.getByLabel("原文 RAG 问题").fill("对象幻觉如何被反事实 grounding 缓解？");
  await page.getByRole("button", { name: "检索原文并回答" }).click();

  const panel = page.locator('[aria-label="evidence grounded rag answer"]');
  await expect(panel).toBeVisible();
  await expect(
    panel.locator(
      ".rag-answer-body, .rag-boundary-grid section, .rag-claim-grid, .rag-evidence-list, .rag-retrieval-explanation, .rag-quality-panel",
    ),
  ).toContainText([
    "POPE 上对象幻觉率降低 12%",
    "尚未覆盖跨模型复现。",
    "回答只覆盖本次检索返回的索引片段。",
    "原文逐字匹配",
    citation.text,
    "本次检索是怎样得到结果的",
    "证据链质量（不是答案正确率）",
  ]);
  await expect(panel.locator(".rag-claim-grid")).toContainText(citation.text);
  await expect(panel.getByText("原文逐字匹配", { exact: true })).toBeVisible();
  await expect(panel.getByText("原文直接支持")).toHaveCount(0);
  await expect(panel.getByText("不代表原文支持该结论，也不证明结论真实。")).toBeVisible();
  await expect(page.getByText("逐字引用")).toBeVisible();
  await expect(page.getByText("本次全部在本机处理")).toBeVisible();
  const retrievalExplanation = page.locator('[aria-label="rag retrieval explanation"]');
  await expect(retrievalExplanation).toContainText("1 候选 → 0 门槛拒绝 → 1 返回");
  await expect(retrievalExplanation).toContainText("object hallucination");
  await expect(retrievalExplanation).toContainText("实际科研检索式：对象幻觉 反事实 grounding POPE metric");
  await expect(retrievalExplanation).toContainText("数据集 / benchmark");
  await expect(retrievalExplanation).toContainText("输出约束");
  await expect(retrievalExplanation).toContainText("必须可定位");
  await expect(retrievalExplanation).toContainText("该分数不是正确率");
  await expect(page.locator('[aria-label="rag automated evidence quality"]')).toBeVisible();
  await expect(page.getByText("96.0/100")).toBeVisible();
  await expect(page.getByText(/证据链分 · 证据链较强/)).toBeVisible();
  await expect(page.getByText("证据链较强")).toBeVisible();
  await expect(page.getByText("全文覆盖").locator("..").getByText("100%")).toBeVisible();
  const dimensions = page.getByLabel("rag answer dimensions");
  await expect(dimensions.locator("div")).toHaveText([
    "主张可追溯100%", "回答相关性100%", "主张忠实性100%", "问题覆盖100%", "事实正确性未评估",
  ]);
  await expect(page.getByText("自动检查不能验证论文结论、因果关系或实验可复现性。")).toBeVisible();
  await expect(page.getByText("该分数不代表结论真实。")).toBeVisible();
  await expect(page.getByText("PDF 全文").first()).toBeVisible();
  await expect(page.getByText("p.9", { exact: true })).toBeVisible();
  await expect(panel.locator(".rag-evidence-card mark")).toHaveText(citation.text);
  await expect(page.getByText("强命中", { exact: true })).toBeVisible();
  await page.getByText("为什么命中这段证据", { exact: true }).click();
  await expect(page.locator('[aria-label="matched query anchors"]')).toContainText("对象幻觉");
  await expect(page.getByText(citation.match_explanation, { exact: true })).toBeVisible();
  const citationButton = panel.getByRole("button", { name: /查看证据 1.*experiments:p\.9:chunk-2/ });
  const evidence = panel.locator(".rag-evidence-card");
  await expect(citationButton).toBeVisible();
  await expect(evidence.getByText("证据 1", { exact: true })).toBeVisible();
  await expect(citationButton).toHaveAttribute("aria-controls", (await evidence.getAttribute("id"))!);
  await citationButton.click();
  await expect(evidence).toBeFocused();
  expect(requestBody.query).toBe("对象幻觉如何被反事实 grounding 缓解？");
  expect(requestBody.evidence_levels).toEqual(["abstract_only", "full_text"]);
  expect(requestBody.refresh_embeddings).toBe(true);
  await expect(page.getByLabel("原文 RAG 问题")).toHaveValue("对象幻觉如何被反事实 grounding 缓解？");
  await expect(page.getByLabel("用户问题")).toHaveValue("这个方向最值得做的一周验证实验是什么？");
  await expect(page.getByRole("button", { name: "检索记忆并回答" })).toBeVisible();
});

test("a failed RAG request is not shown as a successful refusal", async ({ page }) => {
  await mockWorkspace(page);
  await page.route(`**/projects/${project.id}/rag-answer`, (route) => route.fulfill({
    json: {
      question: "测试索引异常",
      status: "failed",
      answer_kind: "no_answer",
      answer: "",
      claims: [],
      unanswered_parts: ["请求未完成"],
      limitations: [],
      retrieval: retrieval([]),
      citations: [],
      citation_validation: {
        available_citation_ids: [], used_citation_ids: [], rejected_citation_ids: [], rejected_claim_count: 0,
      },
      generation_provider: "",
      generation_model: "",
      external_data_transfer: false,
      quality_assessment: null,
      artifact: null,
      warnings: ["本地索引不可用"],
    },
  }));
  await page.goto("/#paper-memory");
  await page.getByLabel("原文 RAG 问题").fill("测试索引异常");
  await page.getByRole("button", { name: "检索原文并回答" }).click();
  await expect(page.getByRole("heading", { name: "本次问答失败" })).toBeVisible();
  await expect(page.locator('[aria-label="rag no reliable hit"]')).toHaveCount(0);
  await expect(page.getByText("安全拒答")).toHaveCount(0);
});

test("restored lexical diagnostics separate FTS candidates, gate reasons and matched concepts", async ({ page }) => {
  const saved = { ...artifact, content_json: JSON.stringify({
    question: "如何检测物体幻觉？", status: "no_reliable_hit", answer_kind: "no_answer",
    claims: [], citations: [], retrieval: {
      ...retrieval([]), retrieval_mode: "lexical_only", scientific_query: "物体幻觉 检测",
      fts_query: '"物体幻觉" OR "object hallucination" OR "检测"', fts_candidate_chunks: 3,
      candidate_chunks: 3, rejected_by_relevance_gate: 1, rejected_by_evidence_gate: 1, rejected_by_min_score: 1,
      matched_concepts: [], missing_concepts: ["物体幻觉"], query_anchor_terms: ["物体幻觉"],
    },
  }) };
  await mockWorkspace(page, [saved]);
  await page.goto("/#paper-memory");
  const panel = page.getByLabel("rag retrieval explanation");
  await expect(panel).toContainText("FTS 候选 3");
  await expect(panel).toContainText("低于最低分 1");
  await expect(panel).toContainText("证据不合格 1");
  await expect(panel).toContainText("命中概念：无");
  await expect(panel).toContainText("缺失概念：物体幻觉");
  await panel.locator("summary").click();
  await expect(panel.getByText('"物体幻觉" OR "object hallucination" OR "检测"')).toBeVisible();
});

test("failed retrieval cannot be replaced by an older refusal during project refresh", async ({ page }) => {
  const prior = {
    question: "上轮问题", status: "no_reliable_hit", answer_kind: "no_answer", claims: [], citations: [],
    retrieval: retrieval([]), unanswered_parts: [], limitations: [], warnings: [], quality_assessment: qualityAssessment(true),
  };
  await mockWorkspace(page, [{ ...artifact, content_json: JSON.stringify(prior) }]);
  await page.route(`**/projects/${project.id}/rag-answer`, route => route.fulfill({
    json: { ...prior, question: "新问题", retrieval: { ...prior.retrieval, status: "failed" }, artifact: null },
  }));
  await page.goto("/#paper-memory");
  await expect(page.getByLabel("rag no reliable hit")).toBeVisible();
  const question = page.getByLabel("原文 RAG 问题");
  await question.fill("新问题");
  const action = page.getByRole("button", { name: "检索原文并回答" });
  await action.click();
  await expect(action).toBeEnabled();
  await expect(question).toHaveValue("新问题");
  await expect(page.getByLabel("rag answer failed")).toBeVisible();
  await expect(page.getByLabel("rag no reliable hit")).toHaveCount(0);
});

test("full-text RAG shows a refusal boundary when no chunk is reliable", async ({ page }) => {
  await mockWorkspace(page);
  await page.route(`**/projects/${project.id}/rag-answer`, async (route) => {
    await route.fulfill({
      json: {
        question: "不存在的火山考古问题",
        status: "no_reliable_hit",
        answer_kind: "no_answer",
        answer: "",
        claims: [],
        unanswered_parts: ["当前索引没有达到相关性阈值的原文证据，无法回答该问题。", "无法确定火山喷发年代。"],
        limitations: ["系统未把低相关 chunk 或零命中结果包装成科研结论。"],
        retrieval: retrieval([]),
        citations: [],
        citation_validation: {
          available_citation_ids: [],
          used_citation_ids: [],
          rejected_citation_ids: [],
          rejected_claim_count: 0,
        },
        generation_provider: "",
        generation_model: "",
        external_data_transfer: false,
        quality_assessment: qualityAssessment(true),
        artifact,
        warnings: ["没有 chunk 达到最小相关性阈值 0.18；未返回低置信度证据。"],
      },
    });
  });

  await page.goto("/#paper-memory");
  await page.getByLabel("原文 RAG 问题").fill("不存在的火山考古问题");
  await page.getByRole("button", { name: "检索原文并回答" }).click();

  await expect(page.getByRole("heading", { name: "当前原文索引无法可靠回答" })).toBeVisible();
  await expect(page.getByText("拒答通过")).toBeVisible();
  await expect(page.getByText("安全拒答")).toBeVisible();
  await expect(page.getByText("没有可靠证据时未生成答案。")).toBeVisible();
  const refusal = page.locator('[aria-label="rag no reliable hit"]');
  await expect(refusal).toBeVisible();
  await expect(refusal.locator(".rag-boundary-grid section, .rag-retrieval-explanation")).toContainText([
    "无法确定火山喷发年代。",
    "系统未把低相关 chunk 或零命中结果包装成科研结论。",
    "本次检索是怎样得到结果的",
  ]);
  await expect(page.locator('[aria-label="rag claim verification results"]')).toHaveCount(0);
  await expect(page.locator('[aria-label="rag citation evidence"]')).toHaveCount(0);
});

test("RAG separates contradiction, insufficiency, and lexical-only checks", async ({ page }) => {
  await mockWorkspace(page);
  await page.route(`**/projects/${project.id}/rag-answer`, async (route) => {
    await route.fulfill({
      json: {
        question: "Does Method X reduce hallucination?",
        status: "partial",
        answer_kind: "extractive_evidence",
        answer: `可直接定位到引用原文的内容：\n1. ${citation.text} [${citation.citation_id}]`,
        claims: [
          {
            id: "rag-claim-supported",
            statement: citation.text,
            citation_ids: [citation.citation_id],
            confidence: "high",
            evidence_level: "full_text",
            verification: {
              status: "supported",
              method: "exact_quote",
              reasons: ["主张是引用原文中的连续逐字片段。"],
              citation_ids: [citation.citation_id],
              provider: "",
              model: "",
              prompt_version: "",
            },
          },
          {
            id: "rag-claim-contradicted",
            statement: "Method X increases hallucination.",
            citation_ids: [citation.citation_id],
            confidence: "low",
            evidence_level: "full_text",
            verification: {
              status: "contradicted",
              method: "rule_based",
              reasons: ["比较方向不一致。"],
              citation_ids: [citation.citation_id],
              provider: "",
              model: "",
              prompt_version: "",
            },
          },
          {
            id: "rag-claim-insufficient",
            statement: "Method X generalizes to every dataset.",
            citation_ids: [citation.citation_id],
            confidence: "low",
            evidence_level: "full_text",
            verification: {
              status: "insufficient",
              method: "rule_based",
              reasons: ["引用中缺少足够的关键实体或关系。"],
              citation_ids: [citation.citation_id],
              provider: "",
              model: "",
              prompt_version: "",
            },
          },
          {
            id: "rag-claim-not-checked",
            statement: "Method X reduces hallucination on POPE.",
            citation_ids: [citation.citation_id],
            confidence: "low",
            evidence_level: "full_text",
            verification: {
              status: "not_checked",
              method: "numeric_lexical",
              reasons: ["引用词面一致，但词面一致不等于语义蕴含。"],
              citation_ids: [citation.citation_id],
              provider: "",
              model: "",
              prompt_version: "",
            },
          },
        ],
        unanswered_parts: [],
        limitations: ["回答只覆盖本次检索返回的索引片段。"],
        retrieval: retrieval(),
        citations: [citation],
        citation_validation: {
          available_citation_ids: [citation.citation_id],
          used_citation_ids: [citation.citation_id],
          rejected_citation_ids: [],
          rejected_claim_count: 3,
        },
        generation_provider: "local",
        generation_model: "extractive-evidence-v1",
        external_data_transfer: false,
        quality_assessment: qualityAssessment(),
        artifact,
        warnings: [],
      },
    });
  });

  await page.goto("/#paper-memory");
  await page.getByLabel("原文 RAG 问题").fill("Does Method X reduce hallucination?");
  await page.getByRole("button", { name: "检索原文并回答" }).click();

  const verification = page.locator('[aria-label="rag claim verification results"]');
  await expect(verification.getByText("原文逐字匹配", { exact: true })).toBeVisible();
  await expect(page.locator(".workflow-step", { hasText: "Paper Memory" })).toHaveAttribute("data-status", "partial", { timeout: 1500 });
  await expect(verification.getByText("存在矛盾")).toBeVisible();
  await expect(verification.getByText("证据不足")).toBeVisible();
  await expect(verification.getByText("仅通过引用格式检查", { exact: true })).toBeVisible();
  await expect(verification.getByText("引用词面一致，但词面一致不等于语义蕴含。")).toBeVisible();
});

test("legacy RAG artifact without verification is conservatively downgraded", async ({ page }) => {
  const legacyArtifact = {
    ...artifact,
    id: "artifact_e2e_rag_answer_legacy",
    title: "rag_answer_legacy.md",
    content_json: JSON.stringify({
      schema_version: "rag_answer.v2",
      question: "Does Method X reduce hallucination?",
      status: "partial",
      answer_kind: "extractive_evidence",
      answer: "Legacy answer",
      claims: [
        {
          id: "legacy-claim",
          statement: "Method X reduces hallucination.",
          citation_ids: [citation.citation_id],
          confidence: "high",
          evidence_level: "full_text",
        },
      ],
      unanswered_parts: [],
      limitations: [],
      retrieval: retrieval(),
      citations: [{ ...citation, project_id: undefined, match_strength: undefined, page_end: undefined }],
      citation_validation: {
        available_citation_ids: [citation.citation_id],
        used_citation_ids: [citation.citation_id],
        rejected_citation_ids: [],
        rejected_claim_count: 0,
      },
      generation_provider: "local",
      generation_model: "extractive-evidence-v1",
      external_data_transfer: false,
      quality_assessment: { ...qualityAssessment(), dimensions: undefined },
      warnings: [],
    }),
  };
  await mockWorkspace(page, [legacyArtifact]);

  await page.goto("/#paper-memory");

  const verification = page.locator('[aria-label="rag claim verification results"]');
  await expect(verification.getByText("仅通过引用格式检查", { exact: true })).toBeVisible();
  await expect(verification.getByText("原文直接支持")).toHaveCount(0);
  await expect(verification.getByText("原文逐字匹配")).toHaveCount(0);
  await expect(
    verification.getByText("旧 Artifact 缺少结构化验证结果；已保守降级为仅通过引用格式检查。"),
  ).toBeVisible();
  const assessment = page.getByLabel("rag automated evidence quality");
  await expect(assessment).toContainText("旧版评分");
  await expect(assessment).not.toContainText("证据链较强");
  await expect(assessment).not.toContainText("所有最终主张都能定位");
  await expect(assessment).toContainText("事实正确性未评估");
  const evidence = page.locator(".rag-evidence-card");
  await expect(evidence).toContainText("未记录命中强度");
  await expect(evidence).toContainText("论文版本未记录");
  await expect(evidence).not.toContainText("undefined");
  await expect(page.getByLabel("rag retrieval explanation")).toContainText("未记录概念覆盖");
});

test("restored conflicting claims keep their numbers, version and parser without inferring evaluation", async ({ page }) => {
  const doi = "10.0001/" + "hypothesis-testing".repeat(12);
  const hits = ["32.4", "33.1"].map((value, i) => ({
    ...citation, citation_id: citation.citation_id + "-" + i, text: "Set5 PSNR is " + value + " dB.",
    paper_title: "图像超分辨率与恢复：" + "Resolution".repeat(18),
    doi, arxiv_id: "2601.00031v" + (i + 1), parser_version: "pypdf.v1", evidence_verified: true,
  }));
  const claims = hits.map((hit, i) => ({
    id: ["earlier", "later"][i], statement: hit.text, citation_ids: [hit.citation_id], evidence_level: "full_text",
    verification: { status: "contradicted", method: "rule_based", reasons: [], citation_ids: [hit.citation_id] },
  }));
  const payload = {
    schema_version: "rag_answer.v3", question: "Set5 的 PSNR 是多少？",
    status: "partial", answer_kind: "no_answer", answer: "", claims, citations: hits,
    citation_validation: {
      conflicting_claim_ids: ["later", "earlier"], available_citation_ids: hits.map(hit => hit.citation_id),
      used_citation_ids: [], rejected_citation_ids: [], rejected_claim_count: 2,
    },
    retrieval: retrieval(hits), limitations: [], unanswered_parts: [], warnings: [],
  };
  await mockWorkspace(page, [{ ...artifact, content_json: JSON.stringify(payload) }]);
  await page.setViewportSize({ width: 320, height: 720 });
  await page.goto("/#paper-memory");
  const panel = page.getByLabel("evidence grounded rag answer");
  await expect(panel).toBeVisible();
  expect(await panel.locator(".rag-boundary-grid, .rag-claim-grid").allTextContents()).toEqual([
    expect.stringContaining("冲突主张：01、02"), expect.stringContaining("存在矛盾"),
  ]);
  const button = panel.getByRole("button", { name: /查看证据 2/ });
  expect((await button.boundingBox())?.height).toBeGreaterThanOrEqual(44);
  await button.focus();
  await page.keyboard.press("Enter");
  const source = panel.locator(".rag-evidence-card").nth(1);
  await expect(source).toBeFocused();
  await expect(source).toBeInViewport();
  await expect(source).toContainText("arXiv 2601.00031v2");
  await expect(source).toContainText("DOI " + doi);
  await expect(source).toContainText("解析器 pypdf.v1");
  await expect(source).toContainText("用户上传 PDF");
  await expect(source).toContainText("33.1 dB");
  await expect(panel.getByLabel("rag answer dimensions")).toContainText("事实正确性未评估");
  expect(await panel.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
});

test("restored RAG quotes highlight only the recorded Unicode range", async ({ page }) => {
  const prefix = "🔎 Evaluation. ";
  const statement = "Set5 PSNR is 32.4 dB.";
  const hit = { ...citation, text: prefix + statement + " Other tests used one GPU." };
  const payload = {
    schema_version: "rag_answer.v3",
    question: "Set5 的 PSNR 是多少？",
    status: "partial",
    answer_kind: "extractive_evidence",
    answer: statement,
    claims: [{
      id: "psnr",
      statement,
      confidence: "high",
      evidence_level: "full_text",
      citation_ids: [hit.citation_id],
      quote_spans: [{ citation_id: hit.citation_id, start: [...prefix].length, end: [...(prefix + statement)].length }],
      verification: { method: "exact_quote", status: "supported", citation_ids: [hit.citation_id], reasons: [] },
    }],
    citations: [hit],
    retrieval: retrieval([hit]),
    citation_validation: {
      available_citation_ids: [hit.citation_id], used_citation_ids: [hit.citation_id], rejected_citation_ids: [], rejected_claim_count: 0,
    },
    unanswered_parts: [],
    limitations: [],
    warnings: [],
    quality_assessment: qualityAssessment(),
  };
  await mockWorkspace(page, [{ ...artifact, content_json: JSON.stringify(payload) }]);
  await page.goto("/#paper-memory");
  const evidence = page.locator(".rag-evidence-card > p");
  await expect(evidence).toHaveText(hit.text);
  await expect(evidence.locator("mark")).toHaveText(statement);
  await expect(page.getByLabel("rag answer dimensions")).toContainText("问题覆盖100%");
  await expect(page.getByLabel("rag answer status")).toContainText("部分回答");
  await expect(page.getByLabel("rag automated evidence quality")).toContainText("证据链较强");
});

test("invalid restored quote cannot keep the recorded strong label", async ({ page }) => {
  const payload = {
    schema_version: "rag_answer.v3",
    question: "Does the method work?",
    status: "complete", answer_kind: "extractive_evidence", answer: citation.text,
    claims: [{
      id: "stale", statement: citation.text,
      citation_ids: [citation.citation_id],
      quote_spans: [{ citation_id: citation.citation_id, start: 0, end: [...citation.text].length + 1 }],
      verification: { method: "exact_quote", status: "supported", citation_ids: [citation.citation_id], reasons: [] },
    }],
    citations: [citation], retrieval: retrieval(), quality_assessment: qualityAssessment(),
  };
  await mockWorkspace(page, [{ ...artifact, content_json: JSON.stringify(payload) }]);
  await page.goto("/#paper-memory");
  await expect(page.getByLabel("rag claim verification results")).toContainText("无法恢复为原文支持");
  await expect(page.locator(".rag-answer-body")).toHaveCount(0);
  await expect(page.getByLabel("rag answer status")).toContainText("证据不足");
  await expect(page.getByLabel("rag automated evidence quality")).not.toContainText("证据链较强");
  await expect(page.getByLabel("rag answer dimensions")).toContainText("主张忠实性未评估");
  await expect(page.locator(".rag-evidence-card mark")).toHaveCount(0);
});

test("partial RAG without supported claims reports conflicting evidence, not an empty answer or safe refusal", async ({ page }) => {
  const quality = qualityAssessment();
  await mockWorkspace(page);
  await page.route(`**/projects/${project.id}/rag-answer`, route => route.fulfill({
    json: {
      question: "Set5 的 PSNR 是多少？", status: "partial", answer_kind: "no_answer", answer: "",
      claims: [], citations: [citation], retrieval: retrieval(),
      citation_validation: {
        available_citation_ids: [citation.citation_id], used_citation_ids: [], rejected_citation_ids: [], rejected_claim_count: 1,
      },
      unanswered_parts: ["当前无法确认 PSNR 数值。"], limitations: [], warnings: [],
      generation_provider: "local", generation_model: "", external_data_transfer: false,
      quality_assessment: {
        ...quality, quality_status: "strong_evidence", score: 100,
        dimensions: { ...quality.dimensions, conflict: true, missing_aspects: ["Set5 PSNR"], coverage: 0, traceability: null, relevance: null, faithfulness: null },
      },
      artifact,
    },
  }));
  await page.goto("/#paper-memory");
  await page.getByLabel("原文 RAG 问题").fill("Set5 的 PSNR 是多少？");
  await page.getByRole("button", { name: "检索原文并回答" }).click();
  await expect(page.getByLabel("rag answer status")).toContainText("证据冲突");
  await expect(page.getByLabel("rag no reliable hit")).toHaveCount(0);
  await expect(page.locator(".rag-answer-body")).toHaveCount(0);
  await expect(page.locator(".rag-boundary-grid")).toContainText("当前无法确认 PSNR 数值。");
  await expect(page.getByLabel("rag automated evidence quality")).toContainText("Set5 PSNR");
  await expect(page.getByLabel("rag automated evidence quality")).not.toContainText("证据链较强");
  await expect(page.getByLabel("rag automated evidence quality")).not.toContainText("100.0/100");
  await expect(page.getByLabel("rag answer dimensions")).toContainText("主张忠实性未评估");
  await expect(page.getByLabel("rag answer dimensions")).toContainText("问题覆盖0%");
});

test("memory keeps raw topic hits distinct from evidence for the requested baseline after reload", async ({ page }) => {
  const topic = {
    ...citation, source: "metadata.abstract", evidence_level: "abstract_only", section: "abstract",
    text: "This paper studies object hallucination.", page_start: null, page_end: null,
  };
  const payload = {
    schema_version: "research_memory_answer.v4",
    question: "object hallucination baseline",
    top_k: 3, hits: [], total_memories: 0, direction_memory: null, reliability_status: "reliable",
    answer: "仅匹配到相关主题。", answer_summary: "仅匹配到相关主题。", warnings: [], claims: [],
    unanswered_parts: ["仍缺少 baseline 的原文证据。"], source_chunks: [topic],
    query_coverage: {
      memory_hit_count: 0, raw_chunk_count: 1, answer_status: "partial",
      coverage: 0.67, status: "partial", requested_facets: ["baseline"], missing_facets: ["baseline"],
      matched_terms: ["object hallucination"], missing_terms: ["baseline"], facet_status: "uncovered",
    },
  };
  const saved = { ...artifact, title: "research_memory_answer_partial.md", content_json: JSON.stringify(payload) };
  await mockWorkspace(page, [saved]);
  await page.route(`**/projects/${project.id}/research-memory/query`, route => route.fulfill({ json: { ...payload, artifact: saved } }));
  await page.goto("/#paper-memory");
  await page.getByLabel("用户问题").fill(payload.question);
  await page.getByRole("button", { name: "检索记忆并回答" }).click();
  for (const refresh of [false, true]) {
    if (refresh) await page.reload();
    const panel = page.getByLabel("memory answer", { exact: true });
    await expect(panel).toContainText("部分覆盖");
    await expect(panel).toContainText("记忆命中 0 篇");
    await expect(panel).toContainText("原文命中 1 段");
    await expect(panel).toContainText("待补证：对照基线");
    await expect(panel.getByLabel("memory unanswered parts")).toContainText("仍缺少 baseline");
    await panel.getByText("查看原文命中片段（1）").click();
    await expect(panel.getByText(topic.text, { exact: true })).toBeVisible();
    await expect(panel.getByText(topic.citation_id, { exact: true })).toBeVisible();
    await expect(page.locator(".workflow-step", { hasText: "Paper Memory" })).toHaveAttribute("data-status", "partial");
    await expect(page.getByLabel("memory synthesized claims")).toHaveCount(0);
    await expect(page.getByLabel("memory reliability boundary")).toHaveCount(0);
  }
});
