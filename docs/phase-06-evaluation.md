# 阶段 06｜双语召回与按当前任务检索

基线：`a8e5430`（阶段 05）。[验收指令](repair-prompts/06-retrieval.md) · [实测输入、检索式和结果](phase-06/retrieval-comparison.json)。临时 SQLite、合成摘要、固定远端响应；没有读取用户论文库或调用在线模型。

## 1. 为什么能搜到“检测”，却搜不到“如何检测物体幻觉？”

[对照输入](../services/api/tests/test_bilingual_retrieval.py)分别建在三个项目，每个项目只有一个标题为 Alpha 的摘要，由 `index_paper_abstract` 建索引。问题 A 为“如何检测物体幻觉？”，B 为“How to detect object hallucination?”。每格是 **FTS 候选数 / 最终命中数**；纯词法和本地混合两种模式分别实跑，结果相同。

| 摘要 | A 修复前 → 后 | B 修复前 → 后 | 仅问“检测”修复前 → 后 |
| --- | --- | --- | --- |
| 中文：本文提出一个检测物体幻觉的新方法… | 0/0 → 1/1 | 0/0 → 1/1 | 1/1 → 1/1 |
| 英文：Our method detects object hallucination… | 1/1 → 1/1 | 1/1 → 1/1 | 0/0 → 1/1 |
| 无关：检测污水中重金属浓度 | 0/0 → 1/0 | 0/0 → 1/0 | 1/1 → 1/1 |

旧查询 A 只搜 `object hallucination`、`object`、`hallucination`，B 只搜 `detect`、`object`、`hallucination`。中文摘要的 FTS 候选为 0，回退候选也因相关性不足被筛掉 1 条。现在两问都生成 17 个检索词项，包括中文原词 `物体幻觉`、连续双字短语 `"物体 体幻 幻觉"`、英文别名及检测动词。JSON 的 `terms_id` 对应完整词表；旧版未记录的分数过滤数为 null。

[检索器](../services/api/src/scholarflow_api/rag_retrieval.py)把扩大召回与判定命中分开。污水摘要可因“检测”进入候选，但正文缺少唯一主题概念 `object hallucination`，相关性门槛剔除 1 条。标题命中、孤立片段或堆叠别名不能替代正文匹配。单问“检测”本身范围宽，命中污水不是该问法的误召。FTS 仍用引号转义，最多 24 项；最低分 0.18、项目与证据过滤保留。[旧索引](../services/api/src/scholarflow_api/rag_index.py)与本地词面向量格式不变，无需重建。

[记忆覆盖率](../services/api/tests/test_memory_source_coverage_contract.py)也按独立概念计数。例如回答涉及物体幻觉却没给 baseline，原先按英文拆词算 2/3，现在是 1/2，缺项仍为 baseline；另一个含数据集与指标的例子从 4/5 变成 3/4。重复双语别名不提高覆盖率或相似度。

## 2. 同一个项目，两个任务是否真的发送了不同查询？

[生产工具注册表对照](../services/api/tests/test_agent_task_retrieval.py)使用同一项目 `keyword=evidence RAG`，按顺序调用文献检索、方向精读、记忆查询。关闭检索缓存，仅用固定响应替代上游 HTTP：arXiv 空，OpenAlex 对每个请求都返回三条相同的合成记录（两篇主题论文和一篇项目词干扰论文）。记录构造好的 HTTP 检索参数；未联网。解析、扩展、排序、卡片、记忆写入、引用和产物均走本地实现。

旧版两轮都发 `evidence RAG`（arXiv：`all:evidence AND all:RAG`）。文献检索都只返回干扰项 *Evidence RAG faithfulness and grounded evidence evaluation*。首轮精读写入这篇，次轮去重后没有新增；两次记忆回答均为 blocked。

| 当前任务 | 修复后 OpenAlex 主检索式（精读相同） | 文献候选 → 有效 | 精读新增 | 记忆键 / 轮次 |
| --- | --- | --- | --- | --- |
| 检索图像超分辨率幻觉评估 | image super resolution hallucination evaluation | 3 → 1 | 1 | evidence RAG / 1 |
| 检索长文档检索问答拒答率 | long document retrieval question answering refusal rate | 3 → 1 | 1 | evidence RAG / 2 |

每次留下与主检索式同名的强相关论文，另两篇偏题被过滤。精读在上游过滤后收到 1 篇。JSON 中列出 arXiv 首次请求、去重后的扩展词、候选分类及逐轮记忆。关闭缓存时文献检索 / 精读生成的 HTTP 请求数分别从 14 / 84 变为 4 / 14、8 / 48，包含多来源和既有扩展；不是独立论文数，也不能据此推断线上速度。

两轮来源请求成功且概念齐全，`search_trace.status=ok`。但文献检索未满 5 篇、方向精读未满 10 篇，两工具均判定 **partial**。记忆查询使用原问题，在同一方向先读到 1 条、后读到 2 条；核对每条主张的引用，两轮均只引用本轮主题论文。两次记忆回答的 `complete` 仅表示完成了本地摘录，不能据此认定科研结论正确。

## 3. 安全、可见性和限制

- [任务投影](../services/api/src/scholarflow_api/agent_search_intent.py)只允许公开词表中的主题及受限扩展，单条不超过 8 个英文词；必需项、排除项与年份在本地检查，精读仍有近三年限制。通用任务才回退到项目中可识别的主题，未知主题、无法安全提取或识别到冲突时提示重述。凭据占位 `查找api_key=POPE` 不发请求，`必须使用PSNR/SSIM` 保留两项。
- [工具实现](../services/api/src/scholarflow_api/services/agent_tool_service.py)分离任务检索和本地记忆键，Agent 记忆查询不向外部向量服务发送原问题。手动检索、显式设置的其他模型服务和本地历史记录不等同于这个出站限制。词表并非开放域翻译器，生僻术语或复杂自然语言约束仍可能漏识别，需核对检索式或手动检索。
- [工作台](../apps/web/src/components/SearchDiagnostics.tsx)显示主检索式、扩展、来源和失败来源、回退原因、命中和缺失概念。未发请求、全部失败、部分失败与无匹配分开显示；旧产物无记录时不从任务猜测。未开放模型自选参数或新增自主补检循环。

## 4. 测试与评估

按[通用回归命令](repair-prompts/README.md)在临时目录执行。另可在仓库根目录运行下列命令重放 18 行召回对照；任务对照见上面的注册表测试，逐项校验出站参数、引文、方向键与数据库记录。

```sh
env PYTHONPATH=services/api/src:services/api/tests .venv/bin/python -c 'import json,test_bilingual_retrieval as t;print(json.dumps(list(t.compare_runs()),ensure_ascii=False))'
```

| 检查 | 实测结果 | 范围 |
| --- | --- | --- |
| Python 单测 | 484 通过，0 失败，0 跳过 | 其中针对性复跑 157 项：双语、任务、索引、检索、Memory、决策、Bounded Agent、报告恢复和质量检查 |
| 前端 / CLI | 59 / 3 通过，均无失败或跳过 | 含旧记录、失败状态和滚动恢复；类型检查与构建通过 |
| Playwright 真实后端 | 3 通过，0 失败，0 跳过 | FastAPI、SQLite、worker、合成 PDF 和本地来源。核对 Set5 / PSNR 召回、检索式与重载后产物，无重复执行 |
| 固定构造回归 | 135 执行，105 可答、30 应拒答，0 异常，0 跳过 | Recall@5、MRR、引用精度、可定位性、论文多样性均 1.0（分母 105），矛盾逃逸和误标全文均 0/105，拒答精度及召回率均 1.0（30/30） |
| 真实论文开发集 | 4 候选、0 验证、0 执行，4 未执行，未评分 | `blocked_missing_resources`，按[资源说明](../evals/real_papers/README.md)提供固定 PDF 和对应 manifest，先验证来源再运行 |
| 在线模型与真实文献源 | 0 次，未运行 | 不属于本阶段离线验收；无付费调用或人工审核要求 |

中途曾有 15/105 可答题误拒答（Recall@5 = 0.857143）。“否定或条件性结论”等问法被拆成独立对象，稀释了模型和数据集覆盖。将这些修饰词保留在科学问题中、从对象计数中分离，另用 VisionTest / SampleSet 正反例验证。未修改评测器、标准答案或降低分数门槛。

**结论：阶段 06 本地验收完成。** 两个原始反例均已修复，未发现阻塞阶段 07 的依赖；本次未执行 07。真实论文和线上检索质量仍未验证。
