# 阶段 01 验收：原文回答与 Memory 覆盖

基线 `902a3f9`，在同一工作树先复现、后修复。结论：**阶段 01 的本地验收通过**。已验证合成 PDF 的实际提取、索引、检索、答案、评分、保存和浏览器刷新。未验证真实论文总体正确率，也未运行付费模型。

## 三组上线前后对照

前两组用 [test_rag_answer_focus.py](../services/api/tests/test_rag_answer_focus.py) 的 `research_pdf` 写入 Results 页。为通过解析并触发分块，重复同一组句子至超过 2600 字符，不添加额外事实。走 `extract_project_paper_full_text → create_project_rag_answer → assess_rag_answer`，限制全文、每篇最多一个 chunk。仅在指定的错误候选测试中模拟生成器响应，模型不参与验证。下文省略回答公共标题和列表编号。范围是引用文本中的 Unicode 码点偏移，左闭右开，不是 PDF 字节位置。

### 1. 短句与数值缺失

问题：`Set5 的 PSNR 是多少？`。输入为以下两句：

> Set5 PSNR is 32.4 dB. We implement all algorithms using a single graphics processor with no test-time augmentation.

- 修改前：`We implement all algorithms using a single graphics processor with no test-time augmentation.`，使用 `paper_control:results:p.1:chunk-0`，`partial / strong_evidence`，证据链 100。句子与问题不相关。
- 修改后：`Set5 PSNR is 32.4 dB.`，同一引用，第 1 页 `[0, 21)`，`partial / strong_evidence`，100。未答项为空。这里 `partial` 指本地逐字摘录，未执行跨文献综合。
- 把第一句替换为 `The study discusses Set5 PSNR but provides no measurements.`：改前发布这句并使用 `paper_control:results:p.1:chunk-1`，100、强证据，未答为空。改后保留该候选，正文为空，使用引用 0，`partial / no_answer / insufficient_evidence`，明确列出缺少 `psnr 数值` 等有直接支持的回答要点。
- 同时询问 PSNR、SSIM，但只给 PSNR：实际只答 `32.4 dB`，覆盖 3/5，未覆盖 `ssim` 与 `ssim 数值`，`review_required`。部分证据不会导致整体拒答。

### 2. 丢失否定与候选冲突

问题：`Does SuperNet improve accuracy on Urban100?`。原文和模拟模型的截断输出分别是：

> There is no evidence that SuperNet improves accuracy on Urban100.
>
> SuperNet improves accuracy on Urban100.

- 修改前：先列肯定句，再列完整原文，均为支持，均指向 `paper_control:results:p.1:chunk-1`。`partial / strong_evidence`，100，拒绝 0。
- 修改后：仅列 `There is no evidence that SuperNet improves accuracy on Urban100.`，同一引用 `[36, 101)`。截断候选为 `insufficient / rule_based`，仅供审计。`partial / review_required`，95，拒绝 1。“没有证据证明提升”不能推为“已证实无提升”。
- 两篇论文各自有完整肯定和否定原文：改前两者同时支持，100、强证据。改后保留 `paper_conflict:results:p.1:chunk-0` 和上述引文，标记冲突，使用引用 0，正文为空，`partial / insufficient_evidence`。同一段报告不同测量值也有回归；`32.40 dB` 和 `32.4 dB` 不算冲突。
- [句界与验证测试](../services/api/tests/test_rag_context_contract.py) 另覆盖汉语否定、前后限定、前人转述、跨句拼接、无关否定、多引文、重复 ID、分块边缘和 Unicode 定位。

旧版没有以下独立分项，旧分不能换算为新分。这里的分母为**最终发布主张**，不是模型生成的全部候选；“—”为没有可评分的主张。

| 修复后实测 | 可追溯 | 切题 | 引文忠实 | 回答覆盖 | 事实正确性 | 证据链分 |
| --- | ---: | ---: | ---: | ---: | --- | ---: |
| 短句 | 1 | 1 | 1 | 1 | 未知 | 100 |
| 只有主题，无数值 | — | — | — | 0 | 未知 | 0 |
| PSNR 有据、SSIM 缺失 | 1 | 1 | 1 | 0.6 | 未知 | 91.7 |
| 拒绝肯定片段，保留否定 | 1 | 1 | 1 | 1 | 未知 | 95 |
| 两篇冲突，无可用结论 | — | — | — | 0 | 未知 | 0 |
| 无可靠命中、空回答 | — | — | — | — | 未知 | 不评分 |

### 3. 论文记忆与原文命中

用 [test_memory_source_coverage_contract.py](../services/api/tests/test_memory_source_coverage_contract.py) 的隔离项目直接索引摘要，再请求 `query_project_research_memory`，问题 `object hallucination baseline`。论文 ID 随临时库变化。摘要：

> Our study evaluates object hallucination in complex natural scenes with visible evidence alignment.

- 修改前：`从 1 篇论文的 1 个原始 chunk 中找到可定位证据`，并列 `Visual observations：Our study evaluates object hallucination in complex natural scenes with visible evidence alignment.`。保存引用 `paper_20b37cc9fcbdba15:abstract:page-unknown:chunk-0`。API 显示 0 记忆、0 原文，产物却有 1 个原文片段；检索词覆盖 0，`missing_facets=["baseline"]` 但未答为空，时间线 `queued`。补上对照方法也没有正确更新覆盖。
- 修改后：`当前命中只覆盖研究主题，没有找到用户指定维度的可定位原文证据。` 未答：“请求维度 `baseline` 没有可定位原文证据。”候选 `paper_6c936c64464fdac9:abstract:page-unknown:chunk-0`，不作为已答引用。0 记忆 / 1 原文，词项 2/3、所问维度 0/1、0 条主张。API、工作流、`memory.answer`、产物均为 `partial`。
- 追加 `Baseline: Greedy decoding.`：保留原文中的该句，引用 `paper_9b3864de7386c54d:abstract:page-unknown:chunk-0`。0 记忆 / 1 原文，词项 3/3、维度 1/1、1 条可定位主张，`complete`，时间线 `done`。摘要证据限制仍显示在警告中。
- 改为追加 `We report no baseline.`：`paper_31ba74db467fe15b:abstract:page-unknown:chunk-0`，词项 3/3、维度 0/1、0 条主张，回答仍为 `partial`。仅标题相符且正文无关时 `blocked`。Memory 不产生 RAG 证据链分或事实正确率。

## 评分含义和边界

- [回答组装](../services/api/src/scholarflow_api/rag_answer.py) 先在各条绑定引文核对完整句，再按[问题要点](../services/api/src/scholarflow_api/rag_focus.py)过滤。先查候选冲突，再挑选最多四条可互补的摘录；拒绝项不进入正文和已使用引用。证据原文保持不变，过长上下文不切断成新“原句”。
- [评分](../services/api/src/scholarflow_api/rag_evaluation.py) 单独复核正文、主张、引用 ID、原句和有记录的范围。覆盖是切题且忠实的已答要点占所问要点的比例。保留原证据链权重（可追溯 20%、引用有效 15%、全文 15%、检索 50%），乘切题且忠实的已发布主张比例，再扣原候选拒绝罚分（每条 5，上限 20）。只有可追溯、切题、忠实、覆盖均完整，且无冲突、拒绝、未答，并满足原有检索和全文门槛才可标强证据。无参考时正确性始终 `unknown`。
- [Memory](../services/api/src/scholarflow_api/research_memory.py) 分开统计命中、正文词项和有引文的维度。前端区分旧产物与新分项、展示未答原因和引用范围。历史原始记录未回写。CLI 无 RAG/Memory 答案展示命令，已执行兼容测试。
- 这是基于句界、词项、局部数值、条件和否定模式的保守规则，并非通用语义蕴含验证。长距离限定、跨页上下文、复杂多条件比较、表格与公式仍可能漏答或误判；独立条件下的不同数值也可能需要读者对照原文区分。不能把合成输入通过率当作真实论文准确率。

## 验收与复现

从仓库根目录运行以下专项，然后按[通用回归命令](repair-prompts/README.md#通用回归命令)在新的临时目录运行全量。专项与全量有重叠，不相加。

~~~sh
sf_run=$(mktemp -d /private/tmp/sf-01.XXXXXX)
env PYTHONPATH=services/api/src:services/api/tests SCHOLARFLOW_MODEL_PROVIDER=local \
  SCHOLARFLOW_AUTO_FETCH_PDF=0 SCHOLARFLOW_DB_PATH="$sf_run/tests.sqlite3" \
  .venv/bin/python -m unittest test_rag_answer_focus test_rag_answer_contract \
  test_rag_evaluation_contract test_rag_context_contract test_phase3_decision_memory_contract \
  test_memory_source_coverage_contract test_real_paper_end_to_end_contract test_real_paper_prediction_runner_contract
~~~

| 范围 | 执行结果 | 说明 |
| --- | --- | --- |
| 后端专项 / 全量 | 82/82；308/308 | 均 0 失败、0 跳过；含 OpenAPI 一致性 |
| CLI / 类型检查 / 构建 | 3/3；通过；通过 | 0 失败、0 跳过 |
| 浏览器模拟 API | 42/42 | 0 失败、0 跳过；含 `rag_answer.spec.ts` 的 9 项、历史恢复和滚动位置回归 |
| 真实本地 FastAPI + worker + Chromium | 1/1 | 0 失败、0 跳过；合成 PDF，核对高亮、Memory、刷新和拒答 |
| `eval:rag` 构造回归 | 135 项完成 | 可答检索和引用 105/105，拒答 30/30，矛盾漏过 0/105，误标全文 0；不测真实总体回答正确率 |
| 真实论文开发集 | 0 项执行，4 条候选待验证 | `blocked_missing_resources`，没有本地 PDF 和实际资源清单；无分数 |
| 外部模型 / 联网 smoke | 0 项执行 | 未授权且不属于本次本地验证，不计为通过或失败 |

**阶段结论：完成。** 无已知阻塞阶段 02 的依赖，本次未执行 02。Agent 最终总状态对原文单独命中的处理仍需在 03 核查。恢复真实论文验证需要按[开发集说明](../evals/real_papers/README.md)提供匹配版本的本地 PDF 和 `resources.local.json`，再运行固定来源验证与离线预测；无需专家审核。
