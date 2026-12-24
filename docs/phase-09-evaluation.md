# 阶段 09｜Agent 运行服务拆分与故障恢复

**结论：本地验收完成。** [阶段要求](repair-prompts/09-refactor.md) · [阶段 08 基线 861d302](https://github.com/lzhzwss121-hue/scholarflow/commit/861d3029acfd199be8d0f9b08344d4f45b1bb38e) · 前置恢复修复 `ce908c7`。没有改排序、科研判据、数据库结构和界面。以下是控制流和接口回归，不是模型能力或论文准确率评估。

## 调用链与职责

`main.py → routers/agents.py`：POST `/agent/plan` 仍由 agent_plan_service 创建并返回 AgentPlanResponse（201）；GET `/agent/runs/{run_id}` 和 POST 同路径 `/cancel` 返回 AgentRunStatusResponse；POST 同路径 `/execute` 返回 AgentExecuteResponse。确认后入队。jobs/handlers.py 经原入口 dispatch、failure、cancellation；bounded_agent_live_smoke.py 仍经 execute、run_agent_loop、get_agent_run_status。测试中的 provider、registry、time 注入点和 run_agent_job(job, execution) 不变。对比基线 AST，原入口 28 个公开函数参数（含默认值和关键字限制）差异 0。

Web 的 apiClient → services/agentService → state/useAgentRunController → lib/artifactHydration → views/AgentRunPanel 未改。仅 running 轮询；终态、切换/卸载及绑定不匹配时停止。历史记录校验项目、计划、运行、报告 ID 和角色；中间文件不填 result_artifact_id。历史决策只在读模型降级，不修改落库报告。

| 基线 agent_run_service.py 内的职责 | 迁移后（services/agent_run_*.py） | 约束 |
| --- | --- | --- |
| 读写 API、选模式、循环与失败回调 | service 保留兼容导入和注入；commands 负责查询、执行、取消 | 仅入口调度一次回退，使用已提交的本地模式，不带入旧模型快照 |
| 摘要、状态、产物展示 | projection + workflow_response | 纯投影；文献、方向、记忆状态复用；执行完成不等同证据充分 |
| 上下文、预算、快照、观察、结果合并 | state | 按真实 step ID；旧 replans 与新计数取较大值；数据库决定限制 |
| 动作、审计、修订 | actions + agent_core + 原 plan_revision_service / repository | 共用参数与允许工具校验；合并审计记账；保留修订验证和幂等键 |
| 运行快照、工具副作用、终态 | progress、dispatch、terminal + 原 agent_report_service / agent_run_repository | 一份发布逻辑，草稿归属核验；保留 job_artifact_scope |
| 模型和固定流程各维护一个循环 | loop 执行共同边界；bounded 和 deterministic 分别选下一步 | 检查取消、运行时间、致命错误、已写时间线、步数，再选动作 |

事务：确认、计划、事件与 enqueue 同一事务。工具意图、结果、修订、回退显式提交后再保存 worker checkpoint；失败工具写入回滚。运行中写入核验租约所有者、有效期和作业范围。终态写入传 commit=False，由最外层 get_connection 一起提交或回滚报告绑定、发布、事件、项目阶段。失败和取消回调在 BEGIN IMMEDIATE 内重读状态；取消请求先落库，再通知队列。失联的最后一次租约由后续 worker 轮询补写缺失失败回调，每轮最多 16 个，不重跑工具。

## 故障注入：实际变化

| 输入及证据 | 原结果 | 现结果 |
| --- | --- | --- |
| [恢复](../services/api/tests/test_agent_report_recovery.py)：模型主动修订后立即崩溃，修订上限 1 | 模型调用/修订/工具/检索为 2/1/0/0，无报告 | 先单独修复；有无中断均 3/1/3/1，报告已绑定 |
| 历史本地计划删除 execution_mode、bounded_agent、report_status | retry_wait，KeyError: execution_mode | 本地模式成功收尾，零命中仍为 partial，检索 1 次 |
| [快照边界](../services/api/tests/test_agent_run_boundaries.py)：只有 replans=2；同工具 prior 和 approved；改写工具、查询或修订 | 新计数为 0；选 prior；分叉快照可覆盖 | 两计数均 2；只更新 approved；旧时间、分叉、缺步骤、计数损坏或双份状态冲突不导入 |
| 修订 provider 返回字典而非候选对象 | retry_wait，'dict' object has no attribute 'audit' | 记录 invalid_plan_revision_candidate，一次确定性修订策略，检索 1 次 |
| 过时失败回调；租约会话置空 | running 被覆盖为 failed；异会话未拦截 | 活跃租约不变；异会话 LeaseLost，在工具前阻止 |
| [最后一次租约过期](../services/api/tests/test_agent_lease_exhaustion.py) | job failed 但 run 一直 running | 未发布时 run failed，仅 1 条失败事件；已发布后丢 ACK，保留原终态和报告，job 仍 failed |

## 同脚本行为对照

[轨迹脚本](../services/api/tests/agent_run_trace.py) 使用真实 worker、生产工具、每场景独立 SQLite，模拟远端、脚本决策和进程中断。固定随机 UUID 分量、哈希种子和离线配置；规范化时间戳及运行秒数。先查事件与轨迹顺序、步骤/修订/来源事件/最终报告关联，再比较完整响应、plan、观察、预算、审计、工具事件、产物及 job。负对照交换事件、改引用或改模型计数均可检出。曾有两处报告差异来自 PDF 开关加载时机，固定导入时的开关后复跑，未过滤报告正文。

以下 10 组在 861d302、ce908c7 和本次重构后三份 JSON 的 SHA-256 均为 `417307a6697da703cf97bccdcad85282d23c04ac644ff2d5932fdc9ed30a6d13`。这不包括上表单独验证的异常路径。

| 场景 | 运行 / 报告 | 工具步 / 模型调用 / 修订 | 作业尝试 / 事件 |
| --- | --- | --- | --- |
| completed | completed / final | 4 / 4 / 0 | 1 / 17 |
| no_hit | partial / final | 3 / 3 / 0 | 1 / 14 |
| invalid_action | partial / missing | 0 / 1 / 0 | 1 / 8 |
| fallback | partial / final | 6 / 2 / 0 | 1 / 23 |
| local | partial / final | 6 / 0 / 0 | 1 / 23 |
| revision | partial / final | 4 / 4 / 1 | 1 / 17 |
| resume_revision | partial / final | 4 / 4 / 1 | 2 / 17 |
| resume_draft | partial / final | 3 / 3 / 0 | 2 / 17 |
| cancel | cancelled / draft | 3 / 3 / 0 | 1 / 17 |
| repeat | completed / final | 4 / 4 / 0 | 1 / 17 |

越界动作被拒绝，工具执行 0 次；允许的 fallback 是另一个场景，首次检索后转固定流程且不重复检索。full report 的 final 表示已发布，零命中仍为 partial，取消后的草稿不对外返回。运行时限另用受控时钟测，不从规范化结果推断性能。

从仓库根目录复跑；仅切换临时副本的基线，始终用当前测试脚本。不同日期、依赖或平台可能影响摘要，应同环境比较。

```sh
sf_trace=$(mktemp -d /private/tmp/sf09-check.XXXXXX)
git clone --local --no-hardlinks . "$sf_trace/base"
git -C "$sf_trace/base" switch --detach 861d302
env PYTHONHASHSEED=0 PYTHONPATH="$sf_trace/base/services/api/src:services/api/tests" SCHOLARFLOW_DB_PATH="$sf_trace/base.sqlite" .venv/bin/python services/api/tests/agent_run_trace.py --output "$sf_trace/base.json"
git -C "$sf_trace/base" switch --detach ce908c7
env PYTHONHASHSEED=0 PYTHONPATH="$sf_trace/base/services/api/src:services/api/tests" SCHOLARFLOW_DB_PATH="$sf_trace/fixed.sqlite" .venv/bin/python services/api/tests/agent_run_trace.py --output "$sf_trace/fixed.json" --compare "$sf_trace/base.json"
env PYTHONHASHSEED=0 PYTHONPATH=services/api/src:services/api/tests SCHOLARFLOW_DB_PATH="$sf_trace/current.sqlite" .venv/bin/python services/api/tests/agent_run_trace.py --output "$sf_trace/current.json" --compare "$sf_trace/fixed.json"
env PYTHONPATH=services/api/src:services/api/tests SCHOLARFLOW_DB_PATH="$sf_trace/tests.sqlite" SCHOLARFLOW_MODEL_PROVIDER=local .venv/bin/python -m unittest test_refactor_contract test_agent_report_recovery test_agent_gap_loop test_bounded_agent_contract test_plan_revision_contract test_durable_jobs_contract test_agent_task_retrieval test_bounded_agent_live_smoke test_agent_search_intent test_agent_search_scope test_decision_round_trip test_memory_source_coverage_contract test_agent_run_boundaries test_agent_run_trace test_agent_lease_exhaustion
```

## 最终验收与未验证项

[通用命令](repair-prompts/README.md#通用回归命令)，不同入口使用独立临时库。定向 168/168（含 test_refactor_contract）属于全量 574/574，不重复累计。模型超时测试的本机模拟服务曾记录 ConnectionResetError，断言通过，全量退出码 0。npm run check、build 通过。CLI 3/3，Web Chromium 63/63（面板、停止轮询、取消、历史报告、后台刷新保持滚动、路由切换复位）；真实本地 FastAPI + worker + Chromium 3/3，使用合成项目与 PDF。以上测试均无失败、跳过。

OpenAPI 35 paths、82 schemas；重构前后排序紧凑 JSON SHA-256 均为 `8fff34d22d90c676a448bfb5b3fe2da0e129e33cc98d6275a5c1b5957d7c0ac2`。生成的 TypeScript 与 packages/schemas/src/api.generated.ts 均为 `dbcdf32073b2e5be653f1c39c618816b07e1510e102e97f35b4380b7bbb93fb4`；index.ts 也未变。

- 构造 RAG 135 题：可答 105，Recall@5 105/105、引用正确 105/105，矛盾漏过 0/105；拒答 30/30，误拒 0。不等同于真实论文问答正确率。
- [真实论文开发集](phase-08-evaluation.md)：4 个候选、验证 0、执行 0，blocked_missing_resources；需获准使用的固定 PDF，质量分不可用。外部模型配合合成工具 0 次，未授权付费调用。未测试公网、真实用户库、多机并发和长时负载。
- 可进入阶段 10 的本地联调，无需等待真实论文语料；本轮未启动。故障恢复依赖 worker 持续轮询，已发布后丢失确认可能出现 job failed 与有效 Agent 终态并存，前端应以经核验的 Agent 快照为准。
