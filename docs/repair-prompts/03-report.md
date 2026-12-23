# 03 · Agent 最终报告、真实状态与恢复一致性

先读同目录 [README.md](README.md) 的通用约束，只执行本阶段。请在 ScholarFlow 中直接修复生产代码并补齐回归测试，不要只给建议。目标是：用户导出的每一项执行声明都能由本次运行记录证明。

## 先复现，再修改

在 `services/api/tests/test_bounded_agent_contract.py` 复用 ScriptedProvider、隔离 SQLite 和生产 ToolRegistry，只替换网络边界的 `search_literature`，返回零篇。用以下两条脚本分别运行，记录数据库、状态 API、时间线及 Markdown/JSON 差异：

1. `literature_search → save_artifact → update_timeline`：原来数据库为 partial/no_reliable_hit，未执行的精读、记忆查询和决策却在报告中全部显示 done。
2. `literature_search → finish`：原来空的文献检索文件能成为最终报告。再测 `literature_search → research_memory_query → finish`，中间问答同样不能冒充最终报告。

## 必须修改

从 `services/api/src/scholarflow_api/` 下这些入口追踪调用，不依赖固定行号：

- 删除 `api_helpers.completed_plan_snapshot` 的全量 done 改写。检查 `services/agent_tool_service.py::save_artifact_tool` 与 `agent_core.py::render_execution_markdown/render_output_summary`。先保存草稿，按最终状态生成报告，明确区分工具执行、业务证据、实验就绪；未执行不能写“已精读十篇”，blocked 不能写“实验方案已生成”。
- 在 `services/agent_run_service.py` 统一受限循环、确定性循环和 fallback 的结果处理。分离中间产物列表与最终报告 ID；只有本项目、本 run 的 save_artifact 成功产物才可作为结果。修正 `_apply_tool_result`、`_eligible_agent_tools`、finish、无可执行工具、停止及收尾分支；禁止取最后一份文件兜底。缺失最终报告时应按剩余预算进入合法保存步骤或诚实终止，禁止无限重试。
- 终态确定后再按同一快照持久化计划、报告、摘要及 trace，避免保存时点早于 timeline；不要只更新 JSON 的 trace。取消、超时、失效租约和写入异常不能伪造成功。重放不可重复创建最终报告、修改其他运行的文件或重复执行已完成步骤。
- 同步修复 `output_summary`、`_restored_tool_outputs`、`_build_agent_context` 和 checkpoint。只恢复实际发生过的观察，保留失败及重试信息；不要为不存在的工具补 done。旧记录缺少归属信息时显示未知，不静默改写历史。

## 验收

在检索后、保存后分别模拟崩溃并恢复；同一脚本应与不中断时的工具资格、证据和终态一致，未执行的 search_mock_papers 不得凭空出现。覆盖正常成功、部分完成、零命中、取消、重复 execute 和预算耗尽。逐步比对 DB、API、Markdown、JSON 和 `apps/web/src/views/AgentRunPanel.tsx`，已结束的运行不得继续轮询或跳回页首。补 Playwright 断言，运行 bounded_agent、durable_jobs、phase3_workflow_truthfulness 契约测试及通用回归；交付两条复现的修复前后结果。
