# 阶段 04｜修复离线评测的错判与假完成

先读同目录 README.md 的通用约束，只执行本阶段。请直接修复 ScholarFlow 的开发评测链路，不要改生产回答来迎合分数，不扩大题库，不要求人工或专家审批。

## 先复现，再修改

在 `services/api/tests/test_real_paper_end_to_end_contract.py` 复用两页 Method Alpha 合成 PDF，改用 v3 的 `development_benchmark`。从 `generated`、空 chunk 哈希、pending 锚点开始，通过真实校验、入库、RAG、预测、评分全链，不能预填正确哈希或模拟回答。为以下反例先写失败测试，再改 `services/api/src/scholarflow_api/`：

1. **同一证据判错。** 原文和答案均为 12 percent，自动锚点评分失败，预填整块哈希却通过。让 `real_paper_dataset.py:validate_development_sources` 与 `real_paper_prediction_runner.py:_normalize_citation` 共用生产解析、切块及规范化。区分短摘录与整块哈希，用经校验的原文位置关联二者；定位歧义应保留原因，不能只凭同页或相似度放行。预填锚点也要重算校验。禁止将标准答案、锚点或期望值传给 RAG。
2. **错误标签被批准。** 保持 PDF、摘录为 12%，只把 gold 和期望同步改成 99%，不得再通过。修复 `_development_label_errors`：既检查标签内部一致，也独立核对摘录中的对象、条件、关系、数值及单位。无法确定时排除并报告原因。拒答样本不能靠某个字符串未出现就断言全文无证据。
3. **数值错配。** 重写 `compare_answer_expectation` 的数值及事实槽匹配，按同一事实绑定指标、对象、值、符号、单位和条件，最后应用容差。28.4 秒且 11 BLEU ≠ 28.4 BLEU；5 毫秒 ≠ 5 秒；12 秒且 31% ≠ 12%；百分比不等于百分点。保留合法别名、同义单位和容差内正例。
4. **一条正确掩盖其余错误。** 修改 `real_paper_evaluation.py:_evaluate_cases`，不要取最佳 claim 代替整份答案。核对实际正文与已发布主张、全部必需事实及每项绑定；正文相反、发布相互矛盾结论、混入未知引用 ID、错版、跨项目、未验证全文均不得判对。区分已拦截的候选与实际发布结论。补齐预测的回答类型映射，保留旧记录读取能力。
5. **假完成。** 修复 `rag_benchmark.py:build_evaluation_report`：记录候选、已验证、实际运行、有效回答、拒答、缺失、受阻及失败数，保留来源校验报告。区分执行覆盖率、回答质量和评分过程状态；无适用分母用 null。全部受阻不能 complete；部分缺失必须显示 partial。合法拒答与执行失败分开。复跑用独立目录，不删除或复用旧库。

## 验收

分别运行后端 unittest 的 `test_real_paper*.py`、`test_rag_benchmark_contract.py` 以及隔离的 `npm run eval:rag`。提交反例前后对照、CLI JSON/Markdown 和每个分母，证明正确 12% 在无预填哈希下可通过，错误 99% 被排除；构造回归仍为 135 例。若前端消费这些字段，同步类型和状态，不能把覆盖率或证据分显示成准确率。未跑真实 PDF 则明确标记。
