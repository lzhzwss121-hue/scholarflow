# 09 · 拆分 Agent 运行服务，保留行为和旧数据

先读同目录 [README.md](README.md) 的通用约束，只执行本阶段。请直接实施小步重构，目标是让每条状态规则只有一个实现，避免修复受限循环后确定性回退仍有同样缺陷。不要同时更换框架、重做 UI、引入新研究功能或借重构更改评分标准。

## 建立基线

定位 `services/api/src/scholarflow_api/services/agent_run_service.py`（复审时约 2599 行，以当前源码为准）。先列出 `routers/agents.py`、`jobs/handlers.py`、`bounded_agent_live_smoke.py`、测试和前端调用方。记录路由、响应、依赖注入点、事务边界与兼容字段。检查前置修复：零命中不得全 done，中间文件不得成为最终报告，恢复不得增加工具或预算。若这些契约仍失败，单独列明并先回到对应修复阶段，不要把错误行为固化成快照。

## 按顺序迁移，每步先跑对应测试

1. 将 `agent_run_summary`、工作流状态映射、API 响应和产物引用提取到无副作用的投影模块。复用 `workflow_response.py` 中含义一致的逻辑，区分步骤状态、运行状态和科研状态。
2. 拆出上下文、工具结果合并、预算与 checkpoint 恢复。支持旧版 `replans`、无新增字段的 plan_json 和历史任务，按真实 step ID 恢复；不得覆盖更新的数据库状态。
3. 迁移动作资格、参数校验与修订编排。继续复用 `agent_core.py`、`plan_revision_service.py` 和 `repositories/plan_revision_repository.py` 的既有职责，避免复制白名单、预算或修订应用规则。
4. 抽取成功、部分完成、取消、失败、停止和终态报告写入，复用 `repositories/agent_run_repository.py`。明确事务和提交责任；保持租约、幂等键、审计和作业产物作用域，避免深层函数意外提交半成品。
5. 最后分离 bounded 与 deterministic 循环。保留原服务作为薄入口，兼容现有公开导入、参数及 provider/registry factory；模式选择和回退只做一次。禁止循环依赖、通配 re-export、复制两个收尾实现或按行数机械切文件。

## 验收

对同一脚本和隔离 SQLite，重构前后比对执行序列、观察、预算、修订、工具事件、最终报告和状态响应；只规范化随机 ID 与时间，仍核对引用关系和先后次序。覆盖正常、无命中、非法动作回退、崩溃恢复、取消及重复执行。运行 `test_refactor_contract.py`、Agent/worker/修订测试、后端全量与 Web、CLI、真实后端 E2E。检查 OpenAPI 和 TypeScript 合同无意外漂移，AgentRunPanel 状态、停止轮询、历史报告和滚动行为不变。交付迁移前后职责表、回归结果和未验证项，不以减少行数作为成功依据。
