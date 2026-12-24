# 阶段 08｜固定 PDF 自动开发评测

基线 [e469c91](https://github.com/lzhzwss121-hue/scholarflow/commit/e469c91fbcc806d5cae99ef49cd403845d592462) · [阶段要求](repair-prompts/08-dataset.md) · [两轮合成输入的逐题记录](phase-08/synthetic-results.json) · [恢复命令](../evals/real_papers/README.md#generate-offline)

**部分完成。** 已实现并运行离线生成、复核、独立作品切分、正式预测和分项报告。真实论文仍为 4 个候选、0 个已验证、0 个尝试，缺最低目标 50 条、配置目标 75 条。没有真实论文质量分数。无需人工审稿或专家标注。

## 1. 真实开发集的资源和覆盖缺口

基线与修复后都运行了 `coverage` 和 `split-check`。仓库 4 题均为英文，3 可答、1 拒答，3 个独立作品、3 个领域。结构与切分通过不代表来源正确。当前无 `resources.local.json`；对[示例清单](../evals/real_papers/resources.local.example.json)逐条检测为 3 个 `missing_resource`，对应 4 题全部未验证。示例的哈希和页数来自[现有记录](../evals/real_papers/cases.development.json)，未实测 PDF。

| 集合 | 独立作品 / 题数 | 领域与候选 | 预期文件与物理页数 |
| --- | ---: | --- | --- |
| train | 1 / 1 | 机器翻译，Transformer 表 2 | `1706.03762v7.pdf`，15 页 |
| dev | 1 / 1 | 自然语言处理，BERT 表 1 | `1810.04805v2.pdf`，16 页 |
| test | 1 / 2 | 视觉语言，CLIP 摘要结果及普遍因果断言拒答 | `2103.00020v1.pdf`，48 页 |

把例子另存为忽略的本地清单，按授权文件配置路径。先按原案例复核，再对更多固定来源运行 [generate → validate → eval:rag](../evals/real_papers/README.md#generate-offline)，各轮使用新目录。两张表目前没有结构解析器；摘要未提及也不能证明全文未报告。因此三份文件不是 4 条通过的承诺，更不能取代多作品的中英文语料。当前三集合已验证作品和题目均为 0，18 种标签均未验证。正文提及表、图、公式、补充材料或版本差异不算已验证相关能力。

## 2. 修复证据

| 输入反例 | 修复前的实测 | 修复后 |
| --- | --- | --- |
| 同一 arXiv 作品的版本链接与 10.48550 DOI 分到 train/test；另测同义中英问题 | 两种输入均被接受 | 独立作品跨集合或近重复问题跨集合均报错 |
| 给普通正文的 12% 事实打上 table 标签 | 已验证 1 | 0，`unsupported_evidence` |
| CLIP 拒答题 | 1 个 pending 正向锚点，与拒答规则冲突 | 正向锚点 0；保留核查位置和探针，仍为 generated |
| 论文先说未报告延迟，后说同条件下为 5 秒；检索文本截断在反证前 | 误判为已验证 1 | 0，未截断页面文本检出同范围冲突 |
| 独立预测输入把 12% 改成 99%，或换成另一 arXiv ID | 仍执行并返回 partial | 预测受阻，不进入检索或得分 |
| 仅预填 validated 和 offline_system_run 字符串，声明资源可用 | 报告 complete | `blocked_invalid_resources`，验证 0，指标 null |
| 开发中把生成的全部 train 记录改成 test | 仍验证 4 | 0，冻结集合标识不一致 |

[生成](../services/api/src/scholarflow_api/real_paper_generation.py)只使用[固定来源](../services/api/src/scholarflow_api/real_paper_sources.py)与[原文规则](../services/api/src/scholarflow_api/real_paper_candidates.py)，[分组](../services/api/src/scholarflow_api/real_paper_splits.py)按身份、别名、标题、哈希和中英文问题词法特征隔离。该方法可能漏掉自由翻译，也可能排除只差一个条件字符的合法题；不保证开放域语义去重。案例 ID、集合摘要用于复跑比对，不是防恶意篡改的签名。

[复核](../services/api/src/scholarflow_api/real_paper_dataset.py)重新提取标签并独立核对题意、原句、值、单位、条件与唯一位置。[解析器](../services/api/src/scholarflow_api/full_text.py)提供未按相关度裁剪的页面文本用于排查拒答反证，不能把它当作额外命中。[预测](../services/api/src/scholarflow_api/real_paper_prediction_runner.py)按题隔离 SQLite，执行正式索引和 RAG；仅传问题、来源身份和运行参数。标签、原文摘录、答案类型、预期位置和探针均不作为检索或生成提示。[评分](../services/api/src/scholarflow_api/real_paper_evaluation.py)和[报告](../services/api/src/scholarflow_api/rag_benchmark.py)核对本轮校验结果；已执行与正确、拒答与正确拒答分列。此次只改离线 CLI、数据契约和测试；Web 没有此开发集展示入口。

## 3. 两轮独立复跑：只用合成 PDF

每轮新建目录、临时 SQLite 和两页测试 PDF。所有 5 个提议中，1 个只差 Dataset A/B 的问题被原有 0.96 近重复规则排除，另有 32 句没有命中生成规则。余下 4 题均为英文、同一作品、仅 train，不能替代开发集或估计泛化。两轮的生成文件、校验文件、预测文件 SHA-256 分别相同；开发评测 JSON 分区完全相同。下表每行是一题，两轮不合并成 8 个样本。

| 题目 | 固定原文事实 | 真实本地 RAG 输出 | 判定 |
| --- | --- | --- | --- |
| Model A 在 Dataset A 的错误率 | 12%，另一条件为 15% | 12%，绑定第 1 页正确引文 | 正确 |
| A 与 B 在 Dataset A 上的比较 | A 优于 B | no_reliable_hit，拒答 | 错误 |
| Model A 在什么情况下失败 | 含噪图像 | no_reliable_hit，拒答 | 错误 |
| Dataset A 上的延迟 | 明确未报告 | 有检索结果，未发布无依据的数值 | 正确拒答 |

执行覆盖 4/4，预测均为 partial，有效回答 1、拒答 3、无效输出 0、受阻 0、失败 0。可答题 Recall@5 为 1/3，正确回答 1/3，引用精度 1/1，正确拒答 1/3（拒答召回 1/1），最终正确 2/4。两道漏答在检索阶段就没有可靠命中。应保留这两题回归，分别检查比较关系和失败条件的检索匹配；本轮没有根据得分改题、放宽阈值或修改线上回答策略。

在仓库根目录每轮先运行以下命令，再接[离线生成说明](../evals/real_papers/README.md#generate-offline)中从 `cases_file=` 起的四条 CLI 命令。只写临时合成文件，勿把该清单配置为默认真实资源。

```bash
sf_run=$(mktemp -d /private/tmp/sf08-synthetic.XXXXXX)
manifest_file="$sf_run/resources.json"
env PYTHONPATH=services/api/src:services/api/tests SCHOLARFLOW_DB_PATH="$sf_run/fixture.sqlite3" \
  .venv/bin/python -c 'import sys; from pathlib import Path; from test_real_paper_generation import synthetic_manifest; synthetic_manifest(Path(sys.argv[1]))' "$sf_run"
```

## 4. 回归及后续依赖

按[通用命令](repair-prompts/README.md)执行，Python 专项将发现模式替换为 `test_real_paper*.py`、`test_rag_benchmark_contract.py`。

- 后端 556/556 通过，无跳过（含真实论文工具专项 124 和 RAG 契约 11）。类型检查、构建通过，CLI 3/3，真实 FastAPI + worker + 合成项目浏览器联调 3/3。
- 浏览器首轮 62/63，记忆页提交了默认问题。原测试单独 1 次、并行重复 10 次均通过，重新全量 63/63。未改测试或界面。[问题输入](../apps/web/src/views/ResearchMemoryView.tsx)在项目载入前可编辑，但 [updateDraft](../apps/web/src/state/useWorkflowController.ts) 无 activeProject 会直接返回，可能丢弃过早输入。未确定首次失败的具体时序；建议阶段 10 人为延迟项目列表再测，包括滚动回归。
- 构造集 135/135 执行：105 个可答均命中、引用正确 105/105，矛盾逃逸和错误全文均 0/105，30 个应拒答均正确拒答。无失败或跳过。这是检索回归，不等于最终答案质量。
- 真实论文：4 候选，0 验证，0 执行，`blocked_missing_resources`；执行覆盖率和质量分均为 null。在线检索、外部模型运行 0 次，live 为 `not_run`，无付费调用。
- 阶段 09 未开始；其 03、07 行为基线可用，真实论文资源缺口不阻塞服务拆分，但继续阻塞本阶段的真实数据验收。
