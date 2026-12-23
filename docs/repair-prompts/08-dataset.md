# 阶段 08｜扩充可离线复跑的真实论文开发评测

先读同目录 README.md 的通用约束，只执行本阶段。请在阶段 04 的校验与评分修复通过后，直接实现 ScholarFlow 真实 PDF 开发集的自动生成、校验和覆盖报告。目标 50–100 个**已验证**案例，无需专家、双人标注、人工裁决或外部模型。不要用样本数量掩盖资源缺失。

## 先确认基线

在仓库根目录运行：

```sh
npm run eval:rag:dataset -- coverage --cases evals/real_papers/cases.development.json
npm run eval:rag:dataset -- split-check --cases evals/real_papers/cases.development.json
```

复审时是 4 条 generated、3 篇论文、0 条 validated；以当前实测为准。检查唯一拒答案例是否仍带 pending 的 `acceptable_source_anchors`，与拒答校验冲突；区分“缺少支持”的核查范围和“可支持答案”的引用，不得删除拒答检查以使案例通过。

## 实现与约束

1. 阅读 `evals/real_papers/README.md`、`cases.schema.json`、`resources.local.example.json` 以及 `real_paper_dataset.py`、`real_paper_prediction_runner.py`、`rag_benchmark.py`。使用明确授权的本地固定 PDF 清单，核对作品、版本、来源、SHA-256、页数、文本层与页码。默认不联网、不读取用户私有论文库、不上传内容。仓库只保存可分发的最小元数据、短证据和校验记录，不提交 PDF、本地路径或密钥。
2. 加入可重复的离线候选生成入口，记录配置、稳定 ID、生成规则版本、来源位置与排除原因。只依据固定原文建立问题、期望事实和干扰项，先冻结标签再运行系统。不得用被测系统的回答反推期望，也不得将 gold、摘录、答案类型、锚点或拒答探针传给检索或生成。生产 runner 仍走真实 PDF 解析、索引与 RAG 服务。
3. 按独立作品分割训练、开发和测试集，跨版本、来源别名及中英近重复不得跨集合；报告各集合的独立工作数、领域和题型。覆盖中英文、正文事实、数值单位、对照条件、局限、拒答和反例。图表、公式、补充材料、冲突版本需有真实相应输入和可验证定位；纯文本提到表号不等于已读表。能力不足时列出未覆盖项，不要伪造通过。
4. 先生成 generated，再独立核对事实与引用；缺资源、无法消歧、标签错误、禁用应分别列明，只有通过本轮固定来源校验的合格案例进入开发指标。独立列出构造集、开发集和未运行的 live 状态。分开报告候选数、已验证数、执行覆盖、有效拒答、失败原因及分母，零分母为 null。不得把开发回归解释为真实科研准确率。

## 验收与交付

补充缺 PDF、错哈希、跨集合泄漏、重复生成、伪造标签、题型缺失、投影隔离测试。运行 `test_real_paper*.py` 和 `test_rag_benchmark_contract.py`。有真实清单时执行以下命令两轮，每轮新建临时目录，对照稳定 ID、题目和结果：

```sh
run_dir=$(mktemp -d /private/tmp/sf-dev-eval.XXXXXX)
cases_file=evals/real_papers/cases.development.json
manifest_file=evals/real_papers/resources.local.json
npm run eval:rag:dataset -- validate --cases "$cases_file" --resources "$manifest_file" --output "$run_dir/validated.json"
env SCHOLARFLOW_DB_PATH="$run_dir/eval.sqlite3" npm run eval:rag -- --real-dataset "$cases_file" --real-resources "$manifest_file" --report-dir "$run_dir/report"
```

更新文档给出生成命令；若有前端展示，标明开发评测及未覆盖数量。缺授权资源时交付工具、已验证数量、具体清单缺口和恢复命令，状态为受阻或部分完成，不要编造 50 条数据。
