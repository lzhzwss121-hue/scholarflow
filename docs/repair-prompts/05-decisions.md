# 阶段 05｜修复研究缺口的独立佐证与实验条件判定

先读同目录 README.md 的通用约束，只执行本阶段。请直接修改 ScholarFlow，让 Gap Board 按独立研究工作计数，让实验计划依据可核验的当前执行条件判断是否就绪。不要删除历史论文、覆盖原始证据或引入人工审批。

## 任务 A：同一项研究只能提供一次独立佐证

从 `services/api/src/scholarflow_api/api_helpers.py:build_paper_id` 与 `fetch_project_paper_dicts` 追到 `research_decisions.py` 的 `collect_grounded_gap_evidence`、`is_corroborated_gap_group`、`build_evidence_quality`、`build_gap_decisions`。复用现有测试的 make_paper 和 make_anchor_card，构造同一标题、DOI、全文 limitation、规范作品 ID 的两条记录，仅将来源改为 arXiv 和 OpenAlex。先证明原实现会从 single_source 升为 corroborated。

- 区分记录 ID、规范作品身份、来源版本及证据片段。保留各条记录和版本，按可信 DOI、无版本 arXiv ID、OpenAlex 映射等建立可审计的关联。检查 `rag_index.py:infer_paper_identifiers` 的标题派生 ID；不能只按标题合并不同工作，也不能因别名缺失虚增独立佐证。身份冲突或不确定时说明原因，不作为新增独立佐证。
- 在所有统计、分组、引用与导出中统一身份口径。同一作品多个版本相互矛盾时保留双方证据并降级。只有至少两项独立工作的已验证全文、相同具体失败模式、可定位且无冲突时，才可按现有其余约束升级。候选缺口不等价于新颖性证明。

## 任务 B：把执行条件从文本猜测改为结构化检查

对照 `api_helpers.py:enrich_paper_card_row`、`paper_card.py:build_minimal_reproduction` 与 `research_decisions.py:extract_execution_detail`、`build_readiness_checks`。复现纯文本可读但同样内容按实际 sections JSON 保存后丢失；以及 API access: not available、Sample size: unknown 被误判 ready。

- 解析真实章节数组及旧版文本，优先使用结构化字段；记录值、单位、出处、适用主体与状态。明确区分论文作者的配置和本项目已具备的资源。URL、关键词或“声明可用”不自动等于权限已核验；否定、未知、占位、冲突须优先处理。样本量需为正，seed=0 有效，预算和阈值须可判定。
- 保留全文四字段锚点和用户硬约束。缺核心锚点或硬约束不满足为 blocked；有锚点但执行条件未确认则 partial，并明确缺项与补齐方法；只有必要项均通过才 ready。没有可信来源时不要凭空补齐或调用真实服务。若当前没有资源输入路径，补最小的项目内条件录入与持久化，不保存密钥。
- 让 API、Agent 工具、历史记录恢复、Markdown/JSON、`GapBoardView.tsx`、`ExperimentPlannerView.tsx` 同口径显示独立作品数、冲突与缺项。保持现有界面风格，不用颜色代替文字。

## 验收

运行后端 unittest 的 `test_phase2_research_decision_quality_contract.py`、`test_phase3_decision_memory_contract.py`，补充真实 SQLite 跨轮写入与重新加载测试。对照单工作、多来源、两篇独立研究、同作品冲突版本、文本与 JSON 等价、明确无权限、资源完整正例。运行 `npm run check` 和相关 workflow E2E，报告修复前后 Gap 类型、独立数量、每个就绪字段及原因。
