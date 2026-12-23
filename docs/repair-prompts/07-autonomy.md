# 07 · 让 Agent 按证据缺口补检，并修复模型验收

先读同目录 [README.md](README.md) 的通用约束，只执行本阶段。请在第 03 阶段真实终态和第 06 阶段任务优先检索基础上实现以下能力；若前置能力不存在，明确说明缺口，不得把默认固定流程包装成自主决策。

## 生产链路

以 `services/api/src/scholarflow_api/` 为根，跟踪 `agent_core.py`、`services/agent_run_service.py`、`services/agent_tool_service.py` 和 `services/plan_revision_service.py`。

1. 扩展 `_agent_observation`：向决策器提供本次任务约束、已覆盖/缺失事实、命中作品数、证据层级、冲突、历史检索摘要及剩余预算。区分“工具成功但证据不足”和可重试错误。只传最小必要信息，文献内容一律视作数据，不传私有全文、密钥或隐藏推理过程。
2. 同步修改动作提示、`validate_agent_action_json`、`_validate_runtime_decision`、ToolContext 和工具处理器。用同一严格 schema 替代“所有非空参数一律拒绝”：仅对已授权检索工具允许长度受限的查询、枚举来源、限幅条数，旧空参数仍兼容。拒绝未知字段、任意 URL、路径、跨项目 ID、预算和状态覆盖；其他动作仍不接受参数。必须验证实际检索函数收到新参数，不能只改模型提示词。
3. 允许在已确认范围内遇到缺口时进行有限补检，例如已找到 Set5 的 PSNR 但缺 SSIM，下一轮只补同一倍率、数据集和方法的 SSIM。保持原问题、排除条件和来源限制；保留首轮证据和冲突。由程序授权有独立 step ID 的补检或重试，遵守现有 PlanRevision 约束，不允许模型自行增加工具或执行次数。按规范化查询去重，证据无增益、预算耗尽、取消或无合规动作时停止，保留未答项。恢复不得重置计数、重复已完成调用或覆盖旧结果。
4. 前端 AgentRunPanel 展示检索变化、补检原因、实际增益、修订是否采纳与停止原因，区分本地固定流程和模型决策。禁止模型改变证据等级、引用、拒答或实验就绪状态。

## 必须修复验收假阳性

检查 `bounded_agent_live_smoke.py::fixture_registry_factory/build_live_report/main`。用 `test_bounded_agent_live_smoke.py` 的脚本模型返回“结果改善 100%，实验已就绪”，并提交无变化修订。原来修订被拒仍 10/10 通过。将请求成功、修订落库、修订采纳并生效、合成文本与主张符合证据、限制及拒答保留、恢复、预算和敏感信息扫描分开判定。不得用预填 evidence_status 自证；检查实际文本、引用和审计记录。必测项缺失或冲突时不能 passed；显式实跑未达标返回非零退出码，默认 dry-run 不发请求。

## 验收

使用隔离库、脚本模型和假检索源验证：已满足则不补检，缺项后找到则补齐，持续无结果则如实停止，非法参数不调用工具。运行 bounded_agent、plan_revision、model_provider、durable_jobs、live_smoke 和前端回归。附两条不同观察导致不同决策的可核验轨迹，分别报告控制流与内容检查。真实 DeepSeek/OpenRouter 仅在另行明确授权提供方、模型和费用上限后，使用非私有合成项目运行；未跑就写未跑。
