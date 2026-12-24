# 阶段 04 验收：离线评测的错判与假完成

基线 [2e6d8e3](https://github.com/lzhzwss121-hue/scholarflow/commit/2e6d8e33c934352e2b79403670035b9ac055b4b3) · [修复要求](repair-prompts/04-evaluator.md) · 合成 PDF 实跑 [CLI JSON](phase-04/synthetic/rag-evaluation.json) / [Markdown](phase-04/synthetic/rag-evaluation.md)

**评测器修复完成；真实论文质量未测。** 两条同义提问均执行，只有一份回答整体通过。此次只改离线校验、预测适配、评分和报告，不改生产回答或扩充题库。Web 端项目内评估不读取这份离线 CLI v4 报告。

## 能复现的错判

[端到端测试](../services/api/tests/test_real_paper_end_to_end_contract.py)生成两页 PDF。按 v3 开发集从 `generated`、空块哈希、`pending` 起步。运行真实 PDF 解析、切块、FTS 入库、检索、RAG、本地预测和评分。期望值、标签、参考位置只供离线校验与评分用。

问题：What error rate does Method Alpha report on Dataset A? 目标为第 1 页 Results 的首句。实际回答：

```text
Directly traceable evidence:
1. Method Alpha reports an error rate of 12 percent on Dataset A. [arxiv-2602.12345:results:p.1:chunk-0]
```

下表是单题对照（top_k=1）。旧版把短摘录和整块文本的校验和混用：空哈希被标记 verified，实际引用却无法命中。现在从同一份 PDF 重算锚点，校验引用在块中的原文位置。上述引用的块哈希为 `76af0d228fac…`，短摘录哈希为 `46bc3514dd14…`。同页但不同位置、非唯一定位或伪造预填值均不能替代匹配。

| 输入 | 基线结果 | 修复后 |
| --- | --- | --- |
| 原文、标签和回答均为 12%，空哈希 | 数值正确 1/1，检索命中、机器锚点、引用精度、绑定、最终正确均为 0/1 | 六项均为 1/1 |
| 同一题预填正确整块哈希 | 六项均为 1/1 | 重算后仍为 1/1 |
| PDF 和摘录不变，标签和期望同时改为 99% | 错误批准 1/1；实际答案仍是 12%，评分 0/1 | 校验 0/1；摘录既不支持标签也不支持期望，不进入预测或评分 |

- [事实绑定](../services/api/tests/test_real_paper_fact_binding.py)：旧版错误接受的“28.4 秒且 11 BLEU → 28.4 BLEU”、“5 毫秒 → 5 秒”、“12 秒且 31% → 12%”及负号丢失均已拒绝。百分比与百分点仍区分。5 seconds 与 5 s 等价；28.4 ± 0.05 BLEU 接受 28.45，不接受 28.451。对象、指标和条件须与同一数值对应。拒答要求范围明确的未报告证据并排查反证，仅仅搜索不到某个词不够。
- [已发布答案](../services/api/tests/test_real_paper_published_answers.py)：保留正确主张，另将正文改为 99%、发布矛盾主张、混入未知引用或错版、跨项目、未验证全文时，旧版可能放行，现均失败。已拦截且未发布的候选不作为正文评分。兼容旧记录；执行失败不算拒答。
- [执行状态](../services/api/tests/test_real_paper_report.py)：校验后全部受阻、初始化全部失败、预测全部缺失过去会显示完成并给零分；现在分别为 `blocked`、`failed`、`blocked_missing_predictions`，评分 `not_run`，质量指标为空。只执行 1/2 时标记 `partial`，最终正确分母是 1。重复运行使用独立目录和数据库。

## 本轮 CLI 和回归结果

| 范围 | 实测 | 结论 |
| --- | --- | --- |
| 合成 PDF 开发集，默认 top_k=5 | 校验 2/3，执行 2/2，非空回答 2，拒答、无效、缺失、受阻、失败各 0 | 来源与总状态 partial，评分过程 complete；最终正确 **1/2** |
| 同一合成集的引用 | 定位 3/3，引用精度 2/3，绑定 1/2 | 定位成功不保证回答切题；所有指标及分母见上方 CLI 报告 |
| 135 例固定构造回归 | Recall@5、引用精度、可定位各 105/105；MRR、单篇多样性均 1.0（各 n=105）；矛盾逃逸、全文误报各 0/105；拒答精度及召回各 30/30 | complete，仅代表固定回归 |
| 默认真实论文开发集 | 4 条候选，校验 0/4，尝试及执行均 0，执行覆盖率 0/0 → null，未评分 | blocked_missing_resources；缺少本地 manifest 与固定 PDF，在执行前受阻，故已验证样本中的 blocked_count 为 0 |
| 后端 unittest | 423/423 通过，含 real_paper 专项 98 和 rag_benchmark_contract 专项 10 | 无失败、无跳过；专项不重复计入总数 |
| CLI、Web、真实后端联调 | CLI 3/3，Web E2E 50/50，真实后端联调 2/2，类型检查和构建通过 | 无失败、无跳过；联调用合成资源，不是真实文献或外部模型 |

**第二份答案为什么不通过？** 问法换成 “Give the reported error rate for Dataset A under Method Alpha.” 后，回答保留上面的正确首句，却又发布了：

```text
2. Method Alpha Dataset A error rate reproducibility baselines ablations limitations and comparison details are reported for audit. [arxiv-2602.12345:limitations:p.2:chunk-2]
```

这句能在原文找到，但没有所问的测量值，且位于未获本题批准的第 2 页 Limitations。报告记录 `wrong_page`、`wrong_section`、`wrong_machine_anchor` 和 `missing_or_ambiguous_measurement`。这暴露出生产回答有时会夹带无关句子；并不是 12% 被再次判错。两个问法共享同一份合成 PDF，不能据此估计真实论文准确率。

## 如何复跑

在仓库根目录使用已有依赖。先运行专项；全量命令和默认 `npm run eval:rag` 见[通用回归命令](repair-prompts/README.md#通用回归命令)。下面复用测试构造器生成三条临时开发候选，不写入仓库题库。独立复跑的 JSON、Markdown 与附录只差生成时间。

```sh
sf_run=$(mktemp -d /private/tmp/sf04.XXXXXX)
env PYTHONPATH=services/api/src:services/api/tests SCHOLARFLOW_MODEL_PROVIDER=local SCHOLARFLOW_DB_PATH="$sf_run/papers.sqlite3" \
  .venv/bin/python -m unittest discover -s services/api/tests -p 'test_real_paper*.py'
env PYTHONPATH=services/api/src:services/api/tests SCHOLARFLOW_MODEL_PROVIDER=local SCHOLARFLOW_DB_PATH="$sf_run/benchmark.sqlite3" \
  .venv/bin/python -m unittest discover -s services/api/tests -p 'test_rag_benchmark_contract.py'

env PYTHONPATH=services/api/src:services/api/tests SCHOLARFLOW_MODEL_PROVIDER=local .venv/bin/python -c 'import sys
from pathlib import Path
from test_real_paper_end_to_end_contract import RealPaperEndToEndContractTest, _build_fixed_pdf
t=RealPaperEndToEndContractTest()
t.setUp()
try:
    t.root=Path(sys.argv[1])
    t.pdf_path=t.root/"alpha.pdf"
    t.pdf_bytes,t.source_hash=_build_fixed_pdf(t.pdf_path)
    original=t._development_case()
    second=t._development_case()
    second.update(case_id="second",question="Give the reported error rate for Dataset A under Method Alpha.")
    wrong=t._development_case()
    wrong.update(case_id="wrong-label",question="Which error rate was measured for Method Alpha on Dataset A in the paper?",gold_claim=original["gold_claim"].replace("12","99"))
    wrong["answer_expectation"]["expected_value"]=99
    print(t._write_inputs([original,second,wrong],development=True))
finally:
    t.tearDown()' "$sf_run"
env SCHOLARFLOW_DB_PATH="$sf_run/synthetic.sqlite3" SCHOLARFLOW_MODEL_PROVIDER=local \
  SCHOLARFLOW_RAG_EMBEDDING_PROVIDER=local SCHOLARFLOW_REAL_EVAL_PREDICTIONS="" \
  npm run --silent eval:rag -- --real-dataset "$sf_run/cases.json" \
  --real-resources "$sf_run/resources.json" --report-dir "$sf_run/synthetic"
```

本阶段不要求人工审批，未调用外部模型或联网论文服务。确定性文本校验可能排除语义等价的改写，也不能从解析缺失的图、表或扫描页证明不存在证据。若要评估真实论文，需按[本地资源说明](../evals/real_papers/README.md#deterministic-validation)准备 `resources.local.json` 和匹配版本、页数、SHA-256 的 PDF，再单独运行默认开发集。阶段 05 未启动。
