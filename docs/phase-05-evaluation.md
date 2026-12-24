# 阶段 05｜独立佐证与实验就绪验收

基线：`afebf6b`（阶段 04）。[任务范围](repair-prompts/05-decisions.md) · [合成输入和实际输出](phase-05/synthetic-decisions.json)。本轮仅用临时 SQLite、本地构造论文、合成核验记录。下文的“通过”指程序按规则分类，**不代表实验已运行、权限真实可用或科研新颖性已证实**。

## 1. 多条记录是否确实代表多项研究？

使用 [study / decide](../services/api/tests/test_gap_work_identity.py) 构造可定位到全文第 11 页的限制：`Our evaluation is limited to single-object scenes.`。第一条来自 arXiv，DOI 为 `10.1234/same`。旧版计算的是记录，未生成独立工作数；表中没有把旧记录数冒充独立工作数。

| 输入 | 修复前：类型 / 支持 | 修复后：类型 / 支持 | 引用条数 / 独立工作数 | 新一致性 |
| --- | --- | --- | --- | --- |
| 单条 | engineering_gap / single_source | engineering_gap / single_source | 1 / 1 | 0 |
| OpenAlex 再收录同一 DOI | true_gap / corroborated | engineering_gap / single_source | 2 / 1 | 0 |
| 第二项工作，DOI 为 `10.1234/other` | true_gap / corroborated | true_gap / corroborated | 2 / 2 | 1 |
| 同一 DOI 的另一条改成 `no longer limited to single-object scenes` | true_gap / corroborated | engineering_gap / conflicted | 2 / 1 | 0 |

同一工作两条相反摘录都能追到原始记录；工作数 1 不代表有一票无争议的支持。相同主题也不自动等于相同失败模式。只有至少两项独立、可定位、已核验的全文证据支持同一具体失败模式，无冲突且一致性 ≥ 0.70 才升级。

- [作品身份](../services/api/src/scholarflow_api/gap_identity.py)：按 DOI、去版本的 arXiv ID、OpenAlex 映射连接记录，版本单列。无可信 ID、别名互斥或缺少必要跨库映射时给出原因，不新增佐证。`title:` 只提示疑似重复，不用于合并或证明独立。不同标题且缺少任何可比映射的别名仍有漏判风险。
- [入库和跨轮测试](../services/api/tests/test_decision_round_trip.py)：同来源同标题的 v1、v2 和另一 DOI 从原先的 1 条变为 3 条，重复导入不再增加。预印本和正式版各留来源及自己的全文链接，同一作品不重复计数。联调库相应从 10 行变成 12 个不同记录 ID、10 个标题，逐条检查来源；标题数不是独立工作数。

## 2. 论文报告和项目条件分开后，哪些项决定就绪？

基线把纯文本里的 `API access: not available` 当成已核验，`Sample size: unknown` 也通过，计划误报 `ready`。同样的内容存进实际章节数组后样本量变为空，计划为 `partial`。正向对照改为 `available`、`500`，旧版仍是纯文本 ready、章节 JSON partial。

现在两种格式解析出相同的作者设置：否定保留为不可用，未知保留为未知，正例样本量均为 500。没有项目条件时，两种格式都为 `partial`。以下为 [ExperimentConditionsTest](../services/api/tests/test_experiment_conditions.py) 的 14 项检查；JSON 中逐项保留输入主体、来源、值、单位、状态、理由及补齐建议。

| 检查项 | 完整项目示例 | 通过依据或不通过原因 |
| --- | --- | --- |
| anchor | Method Alpha | 同篇论文有可定位的主张，跨论文、越界页码、摘录不支持字段均不能通过 |
| dataset | POPE | 全文数据集与锚点绑定 |
| baseline | LLaVA-1.5 | 全文基线有对应摘录，不自动充当本项目模型 |
| metric | accuracy | 全文指标与实验目标对应 |
| code_or_api | code / verified | 合成记录含本地测试通过和修订号；仅有网址、自称可用或明确无权限均不通过 |
| model_version | LLaVA-1.5 | 项目明确版本，不沿用作者设置 |
| sample_size | 500 samples | 需正整数；unknown、0 不通过 |
| seed | 0 | 非负整数，0 有效 |
| run_protocol | `python evaluate.py --config flb.yaml` | 项目提供具体运行指令，系统不执行 |
| compute | 1x A100 40GB | 项目声明具体资源；不能借作者设备满足用户硬约束 |
| resource_budget | 8 GPU-hours | 正数及单位明确，与可用额度相容 |
| annotation | not_required | 该案例无新增标注要求，不添加人工审批 |
| success_threshold | accuracy ≥ 85% | 项目指标、方向、数值明确；与作者 82% 分开 |
| stopping_threshold | stop after 8 GPU-hours | 停止点未超预算；1 小时预算却 120 分钟后停止会冲突 |

实测：仅有作者配置时，4 项 ready、9 项 unknown、1 项 not_required，整体 partial。完整输入只改为无权限和未知样本量时，11 项 ready、1 项 unavailable、1 项 unknown、1 项 not_required，仍为 partial。本地代码和 API 两个完整正例均 ready（13 项 ready，1 项 not_required）。API 正例用合成的提供方、成功记录及 1000 requests 额度。若缺全文四字段之一或不满足硬约束则为 blocked，例如要求 24GB 以内但项目配置为 2×40GB。

## 3. 真实后端、恢复和接口约定

[浏览器联调](../apps/web/e2e/real-backend.spec.ts) 经本地 FastAPI 上传三页合成 PDF，解析出 POPE / COCO、LLaVA 等基线及 accuracy 等指标。浏览器打开“录入项目执行条件”，填写合成记录并重新评估，刷新后撤销访问，再次刷新。SQLite 的 `experiment_plan.md` 快照与界面一致：

| 轮次 | 计划 | 访问状态 | 样本量 | seed |
| --- | --- | --- | --- | --- |
| 仅上传有完整锚点的 PDF | partial | unknown | 空 | 空 |
| 保存本项目条件 | ready | ready | 500 | 0 |
| 撤销访问 | partial | unavailable | 500 | 0 |

另一个项目使用不完整的 PDF，计划为 blocked。历史文件保持原文；旧 Agent 状态缺核验字段时不会凭旧的 ready 恢复为就绪。跨轮测试还验证，撤销后即使向 Agent 提供先前已通过的上下文，也按数据库最新条件判断。

- `GET /projects/{project_id}/execution-conditions` 读取当前项目唯一一份条件，无记录返回 `{}`。SQLite v7 按项目和论文绑定。
- `POST /projects/{project_id}/research-decisions` 省略 `execution_conditions` 沿用已保存值；传非空对象需带本项目的 `anchor_paper_id`，整体替换；显式传 `"execution_conditions": {}` 清空后重新评估。不会把另一篇论文的记录当作当前条件。不得填写密钥；前后端会拒绝可识别的凭据模式。
- [检查规则](../services/api/src/scholarflow_api/experiment_conditions.py)、[决策及导出](../services/api/src/scholarflow_api/research_decisions.py)、[API 服务](../services/api/src/scholarflow_api/services/research_decision_service.py)、[Gap Board](../apps/web/src/views/GapBoardView.tsx) 和 [Experiment Plan](../apps/web/src/views/ExperimentPlannerView.tsx) 使用相同判断。同步更新了 OpenAPI、共享类型、Agent 工具、历史恢复和工作流状态。CLI 不消费决策字段。

## 4. 复现与验证边界

使用[通用回归命令](repair-prompts/README.md#通用回归命令)，先把 unittest 的 `-p` 分别换成以下完整文件名，再跑全量。测试数据库与真实项目隔离。

| 专项文件 | 通过 / 执行 |
| --- | ---: |
| test_phase2_research_decision_quality_contract.py | 6 / 6 |
| test_phase3_decision_memory_contract.py | 14 / 14 |
| test_gap_work_identity.py | 13 / 13 |
| test_experiment_conditions.py | 12 / 12 |
| test_decision_round_trip.py | 5 / 5 |

- 后端 453/453（包含上表 50 项）、CLI 3/3、常规 Playwright 54/54（含滚动位置回归）、真实后端配合合成数据 Playwright 3/3，均无失败或跳过。`npm run check` 与 `npm run build` 通过。
- `npm run eval:rag` 构造题完成 135/135，无失败或跳过。105 道可回答题 Recall@5、MRR、引用精度、可定位率和论文多样性均为 1，矛盾漏放和全文误报均为 0；30 道拒答题精确率、召回率均为 1。这是 RAG 回归，不是对研究缺口准确率的测量。
- 真实论文开发集：4 个候选，0 个验证、0 个执行，4 个因固定本地 PDF 缺失未执行，状态 `blocked_missing_resources`，未评分。补齐固定资源与对应清单后重跑，不能用构造题替代。
- 外部模型配合合成工具：0 次，未授权调用；未实测外部权限、GPU 或训练。核验记录可被错误填写，规则无法独立证明其真实性。

**阶段 05 结论：本地验收完成。** 未发现阻塞阶段 06 双语召回与任务检索的依赖，尚未开始 06。固定 PDF 缺口影响后续真实论文评测。
