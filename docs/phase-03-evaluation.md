# 阶段 03 验收：Agent 最终报告与中断恢复

基线 `912a1ec`。按 [Prompt 03](repair-prompts/03-report.md) 先复现再修复。**本地验收通过**。正式报告只证明本次运行有可核对的收尾快照；不证明问题已解决、证据可靠或可以开展实验。

## 1. 零命中：相同输入，三条执行路径

[test_bounded_agent_contract.py](../services/api/tests/test_bounded_agent_contract.py) 中的 `_run_production` 使用临时 SQLite、脚本控制的 ScriptedProvider、真实 ToolRegistry、DurableWorker、状态接口、时间线和产物读取。项目关键词 `evidence RAG`，任务 `Find evidence and stop safely when it is insufficient.`，远端文献检索替换为 `LiteratureSearchResult("evidence RAG", [], [], [])`。以下是本次实测，重跑时 ID 会变化。

### A. literature_search → save_artifact → update_timeline

修复前 `run_40f1b609433b4292`：DB 和 API 都是 `partial`，摘要为 `no_reliable_hit: no reliable paper evidence was established.`。计划中创建、保存和时间线 done；检索、精读、记忆问答、决策 blocked。实际工具结束事件只有检索 blocked、保存 done、时间线 done，收尾事件为 partial。然而 `agent_run_run_40f1b609433b4292.md` 和 JSON 的七步全为 done，Markdown 甚至写着：

> - [done] 执行方向级十篇论文精读 -> `direction_review`

JSON 顶层 trace 3 条，内层 `plan.bounded_agent.trace` 只有 1 条。

修复后 `run_dad20686a2004383`：`partial / final`，结果 `artifact_324b24da79bd494d`。报告 JSON 的 plan 和 DB 快照逐字段相等，内外 trace 均为 3；API、Markdown、JSON 七步同为 `done, blocked, blocked, blocked, blocked, done, done`。时间线仍只包含三项实际工具及收尾，没有生成精读、记忆或决策的观察。报告原文：

> partial: evidence=no_reliable_hit; intermediate artifacts=1.
>
> Evidence: no_reliable_hit · Experiment readiness: not_run
>
> - [blocked] 方向精读与证据整理 -> `direction_review` · not run

### B. 提前 finish，无保存动作

| 执行脚本 | 修复前 DB 结果 ID / API 返回文件 | 修复后 DB、API 与时间线 |
| --- | --- | --- |
| literature_search → finish | `run_b696bef18cff4158`：`artifact_cbdabf04bf314819`，`# Paper Table` 被当作最终报告，无计划或运行编号，JSON 却追加了 1 条 trace | `run_9be00c36246e4351`：`partial / missing`，ID 和报告均为空；1 份中间表，检索 blocked，运行 trace 2 条 |
| literature_search → research_memory_query → finish | `run_5ed67a34057f4ffa`：`artifact_8269ab40d08046b7`，`# Research Memory Answer`，`Reliability: no_memory`、`Answer status: blocked`，JSON 被追加 2 条 trace | `run_8cf8b185b7354e3d`：`partial / missing`，ID 和报告均为空；2 份中间文件，检索和问答 blocked，运行 trace 3 条 |

修复前 B 两次运行状态也是 partial，时间线都没有保存或更新时间线工具。修复后两次 finish 均被拒绝，时间线记录 `bounded_agent.stop: blocked`，摘要为 `partial: finish rejected: no verified save_artifact draft (no_reliable_hit)`。中间文件保留原始 Markdown 和 JSON，不写入 Agent trace。没有自动循环补救。

## 2. 正向对照与恢复

- 限定计划，任务 `object hallucination baseline`，5 篇合成摘要均含 `Baseline: Greedy decoding.`。此前因记忆条目为零误报 no_reliable_hit。修复后 `run_ab961a10de724bdd` 输出 `completed_with_warnings: evidence=reliable; intermediate artifacts=2.`，报告为 `0 memories, 5 source chunks, answer=complete.`。这是原文片段支持，不是 5 条独立记忆。
- 限定检索与方向精读，10 篇相关合成文献。修复后 `run_78d5abf6efb9469e` 输出 `completed: evidence=relevant_readings; intermediate artifacts=14.` 和 `Direction Review: complete, 10 cards, 10 relevant.`。重复 execute 不重跑、不增加报告。
- 空结果下的本地确定性流程和模型 fallback：原报告会写 `Research Decision: 2 gaps and experiment plan generated.`；现在报告为 `experiment=blocked`，未调用模拟检索时不会声称使用了演示论文。

[test_agent_report_recovery.py](../services/api/tests/test_agent_report_recovery.py) 对零篇和一篇输入分别在检索、保存、时间线的真实 checkpoint 后注入崩溃，令原 worker 租约过期再接管，对比不中断运行：

| 断点 | 修复前偏差 | 修复后观察及资格 |
| --- | --- | --- |
| 检索后 | 中间表即被当成已保存报告；恢复多出 search_mock_papers | 仅 literature_search，未保存，报告 missing；可选 direction_review、research_memory_query、save_artifact |
| 保存后 | 恢复丢失 save_artifact，混入模拟检索 | 观察为 literature_search、save_artifact；报告 draft，仅可选 update_timeline |
| 时间线后 | 旧导出早于终态，取消后仍可能保留结果 ID 和完成事件 | draft 只收尾一次，不再请求动作。三种断点均与不中断运行一致：检索一次、单份正式报告、partial |

附加反例：过期 worker 原可自行续租；取消确认时丢租可能卡在 running；迟到的错误/取消回调可覆盖已提交结果；120 秒预算下第 121 秒返回 finish 仍能发布；去掉另一条运行检查点的 run_id 可使当前检索调用变为 0；篡改导出计划后仍显示 final。修复后逐项断言：过期写入被拒，接管取消不再执行工具，旧回调无效，超时只留草稿，不匹配或缺归属的检查点被忽略，矛盾快照只读显示 unknown。此外覆盖失败、重试、达到步数上限、SQLite 发布写入失败回滚、报告提交后 worker 确认中断与跨运行草稿。

## 3. 实现及复跑

- [运行服务](../services/api/src/scholarflow_api/services/agent_run_service.py) 与[报告服务](../services/api/src/scholarflow_api/services/agent_report_service.py)：受限、确定性和回退共用工具结果处理及收尾。保存步骤只建草稿；校验项目、运行、生产工具、成功观察和文件角色后，同一事务发布终态、Markdown、JSON、摘要、trace 及时间线。旧数据不回填。任务层的 completed 代表 worker 正常退出，不等于研究成功。
- [租约实现](../services/api/src/scholarflow_api/jobs/repository.py) 与 [worker](../services/api/src/scholarflow_api/jobs/worker.py)：写锁内校验有效期及归属，取消与已提交终态隔离。仅承诺已提交步骤不会重放；未提交的外部请求不能据此推断只发过一次。
- Python 响应、OpenAPI、TS 类型和 CLI 提示同步。执行/状态响应新增归属及报告字段；`artifact_refs` 是中间文件，只有 `report_status=final` 才返回 `result_artifact_id` 和 `artifact`。[面板](../apps/web/src/views/AgentRunPanel.tsx) 分开显示证据、实验和报告。当前标签页按项目缓存运行与计划 ID；刷新只读取，不自动执行，不按文件名选择结果。终态停止轮询，迟到响应不覆盖取消，不重置滚动位置。未承诺跨浏览器恢复所选运行。

从仓库根目录执行专项，其余用[通用回归命令](repair-prompts/README.md#通用回归命令)：

```sh
sf_run=$(mktemp -d /private/tmp/sf03.XXXXXX)
env PYTHONPATH=services/api/src:services/api/tests SCHOLARFLOW_DB_PATH="$sf_run/tests.sqlite3" SCHOLARFLOW_MODEL_PROVIDER=local SCHOLARFLOW_ALLOW_ABSTRACT_TRANSFER=0 SCHOLARFLOW_ABSTRACT_TRANSLATION=0 .venv/bin/python -m unittest test_bounded_agent_contract test_phase3_workflow_truthfulness_contract test_durable_jobs_contract test_plan_revision_contract test_bounded_agent_live_smoke test_memory_source_coverage_contract test_agent_report_recovery
npm run generate:api-types
```

| 验收类型 | 结果 | 范围与限制 |
| --- | --- | --- |
| 后端 | 专项 82/82；全量 370/370，失败、跳过均 0 | 专项已包含在全量内。含 bounded 23、报告恢复 17、durable jobs 10、workflow truthfulness 7 |
| 类型与构建 | API 类型生成、check、build 通过；CLI 3/3 | 未修改远端配置 |
| 浏览器 | 50/50，失败、跳过均 0 | 包含 [4 条报告专项](../apps/web/e2e/agent_report.spec.ts)，使用接口夹具 |
| 本地真实后端 + 合成资料 | [2/2](../apps/web/e2e/real-backend.spec.ts)，失败、跳过均 0 | FastAPI、worker、Chromium；`run_8248064aa1b34bdf`，18 份中间文件，`artifact_271faae66c694f7d` 为正式报告，运行 partial、证据 partial、实验 blocked。刷新增加 1 次状态读取，execute 总共 1 次 |
| 构造 RAG 回归 | 135 项执行；105 项 partial，30 项 no_reliable_hit | Recall@5、引文定位、拒答精确率及召回率均 1，矛盾逃逸和误报全文均 0。不是 135 个完整正确答案 |
| 真实论文自动开发集 | 4 条 generated，验证 0、执行 0，无分数 | blocked_missing_resources；缺固定 PDF 和 `evals/real_papers/resources.local.json`，按[资源说明](../evals/real_papers/README.md)配置后重跑。无需人工审核 |
| 外部模型 + 合成工具 | 未运行，0 次调用 | 未授权付费调用；离线契约不等于 live_provider_fixture_tools，未测联网检索 |

结论：阶段 03 完成，没有发现阻塞 04 的本地依赖。真实论文资源仍缺失，本轮不评估真实科研准确率；未执行阶段 04。
