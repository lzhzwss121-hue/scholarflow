# 阶段 01 · P0｜让回答切题、忠实于原文

先读同目录 README.md 的通用约束，只执行本阶段。请在 ScholarFlow 实际修改代码、补回归测试并运行，不要只写方案。目标是区分“找到了段落”“原文支持主张”和“回答了问题”。

## 先复现

用隔离 SQLite 和自建可解析的合成 PDF，经 `services/workflow_runtime.py::extract_project_paper_full_text` 上传，再调用 `services/rag_service.py::create_project_rag_answer`。保留真实解析、索引、检索、验证和打分，只在需要时模拟模型返回。先写以下失败测试：

1. 原文为“Set5 PSNR is 32.4 dB. We implement all algorithms using a single graphics processor with no test-time augmentation.”。问“Set5 的 PSNR 是多少？”，当前只返回 GPU 句，证据链 100 分。要求答出 Set5、PSNR、32.4 dB。删去数值句但保留相关主题时不能补写数值或判为强证据。
2. 原文为“There is no evidence that SuperNet improves accuracy on Urban100.”，让生成器只返回带有效引用的“SuperNet improves accuracy on Urban100.”。肯定句不得通过验证、进入答案或与原句同时显示为支持；正确完整引文应保留。另测中文否定、只在某条件成立、转述前人观点和跨句截断。
3. 仅索引含 object hallucination、没有对照方法的摘要，问“object hallucination baseline”。即便主题命中，也应明确缺少 baseline，不能一边显示未覆盖，一边清空未答部分。

## 实现与验收

- 修改 `rag_answer.py` 的 `select_query_focused_sentence`、`build_extractive_claims`、`verify_claim_support` 和答案组装。去掉按 40 字符硬淘汰的逻辑；保留带数字、单位、实体的短句，按所问对象、指标、条件排序。引用需能回到原文范围，检查所在完整句的否定作用域、归属和限定语，不能仅因子串命中就判支持，也不能因整段存在其他否定句而误杀。无法确认时降级；候选冲突不得作为一致结论。
- 修改 `research_memory.py::query_research_memory` 和对应 service。合并原始片段后重新按用户问的维度计算覆盖与未答项，区分记忆命中和原文命中，统一 API、时间线、保存产物和恢复结果。零可靠证据保持拒答，部分命中只回答有依据的部分。
- 在 `rag_evaluation.py` 分列可追溯性、回答相关性、主张忠实性、问题覆盖及可判定的正确性。无参考答案时正确性为未知，不能用检索分代替；不切题或冲突时不得给总体强证据标签。同步 schema、前端类型、`RagAnswerPanel.tsx`、`ResearchMemoryView.tsx` 和旧产物兼容，沿用现有视觉。禁止题目特判、强行降分或一律拒答。
- 运行 `test_rag_answer_contract.py`、`test_rag_evaluation_contract.py`、`test_phase3_decision_memory_contract.py`、`rag_answer.spec.ts` 及通用回归。交付上述三组对照的修改前后回答、引用、状态及分项指标。
