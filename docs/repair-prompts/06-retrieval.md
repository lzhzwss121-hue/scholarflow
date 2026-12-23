# 阶段 06 · P1｜中文原词召回和当前任务优先检索

先读同目录 [README.md](README.md) 的通用约束，只执行本阶段。请实现确定性首轮检索并验证真实调用链；不在此阶段开放模型工具参数或增加自主补检，后者属于阶段 07。

## 先复现两组对照

1. 在隔离 SQLite 中用 `index_paper_abstract` 分别索引两份标题不含查询词的摘要：“本文提出一个检测物体幻觉的新方法，在自然场景中通过可见证据对齐评估物体的真实性与定位准确性。”和“Our method detects object hallucination in complex visual scenes through careful evidence alignment.”。分别问“如何检测物体幻觉？”，原先中文 FTS 候选和最终命中均为 0，英文均为 1；单问“检测”又能命中中文。要求中英文均可查到，另测英文提问命中中文。
2. 同项目 `keyword=evidence RAG`，分别执行“检索图像超分辨率幻觉评估”和“检索长文档检索问答拒答率”。当前均调用 `search_literature("evidence RAG", max_results=12, sources=["arxiv","openalex"])`。仅模拟远端响应，在生产工具注册表中记录实际出站检索式、返回论文和写入的记忆方向，不能用重写后的模拟工具替代被测链路。

## 修改和验收

- 从 `rag_index.py::build_lexical_index_text` 追到 `rag_retrieval.py` 的 `split_query_intent`、`retrieval_anchor_terms`、`build_fts5_query`、锚点匹配和相关性门槛。保留中文原词、必要双字词和英文别名，区分候选召回和最终匹配。按科学概念分组，同义表达只计一次覆盖；不能靠堆别名、孤立单字或通用词提高得分。保留查询转义、词项上限、项目隔离、证据过滤和旧索引兼容；若改索引格式，提供可重复安全重建方案。
- 在 `api_helpers.py::infer_agent_direction` 与 `services/agent_tool_service.py` 分离“本轮搜索词”和“稳定记忆方向键”。文献检索和方向精读用任务的研究对象、指标和硬约束，复用 `literature.py` 的意图、扩展和排序；项目词仅作相关上下文或任务没有主题时的回退。记忆读写使用一致方向键，回答仍针对当前问题。保留手动检索、既有历史、轮次、预算及 `services/agent_run_service.py` 的参数限制。
- 只外发允许的最小主题词；不得直接拼接完整任务、私有路径、笔记或凭证。无法安全提取时不发请求，提示用户明确主题。界面沿用现有设计，展示脱敏后的实际检索式、来源、回退原因以及命中和缺失概念；失败不伪装成无结果。
- 加入纯词法和本地混合两条路径，覆盖无关摘要仅含“检测”、中英别名重复、格式指令、排除对象、敏感占位符、同任务重跑和跨项目隔离。运行 `test_rag_retrieval_contract.py`、`test_rag_index_contract.py`、`test_bounded_agent_contract.py`、Memory 与前端回归。提交两组实测前后对照，列出词项、候选数、有效命中、筛除理由和方向键，不得靠整体降阈值通过。
