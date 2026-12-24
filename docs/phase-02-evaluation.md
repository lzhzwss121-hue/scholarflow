# 阶段 02 验收：按原文精读与摘要翻译

基线 `d0d68fe`。按 [Prompt 02](repair-prompts/02-paper-card.md) 先复现，再修复和回归。**本地验收通过**。以下为合成输入的实测记录，不是对真实论文总体正确率、数学推导或双语语义等价性的评估。

## 1. 同一论文，只替换一个词

[test_card_source_contract.py](../services/api/tests/test_card_source_contract.py) 用 pypdf 生成两页 PDF，题名 `SharpSR for Image Super-Resolution`。第 1 页 Method 段：

> To reproduce our workflow, run convolution on the input. We introduce a novel loss function and prove a new theorem about reconstruction error. We evaluate PSNR and SSIM on Set5 and Set14.

对照版只把 `workflow` 改成 `approach`。两版都有独立 Experiments 段（16 行编号的固定预处理与随机种子说明，满足原有解析门槛），第 2 页 Limitations 段为 `Our method is limited to the tested inputs and may fail on unfamiliar samples.`。摘要单独来自元数据，见下节。没有公式、证明过程、具体性能结果或基线输入。

- 上传路径：`extract_project_paper_full_text → persist_project_paper_card → generate_deep_paper_card`，另从临时 SQLite 取回卡片和 Markdown/JSON 产物。
- 方向路径：`build_direction_readings → generate_deep_paper_card`，用同一组 PDF 字节替代远端下载。另跑 `execute_project_direction_review`，只替换远端检索与下载，实际解析、落库、读取方向产物和 Paper Memory。单篇结果为 `partial`，不是完整的十篇综述。

### 修复前：两入口均出现的第 6 节

`workflow` 版：

> 这项工作以系统流程为核心，未把贡献建立在新的损失函数或定理上。可将 `Image Super-Resolution` 表示为状态转移：历史任务轨迹 → 结构化程序性记忆 → 按任务或子任务检索 → 分配给协调器与任务智能体 → 执行并评价。方法机制是：We introduce a novel loss function and prove a new theorem about reconstruction error. 主要实验量化指标为 `PSNR`。

`approach` 版：`content=""`。旧逻辑按关键词选领域模板，前者与同段原句矛盾，后者漏掉了作者的数学声明。任务名还曾引用与任务无关的 `We evaluate PSNR and SSIM on Set5 and Set14.`。

### 修复后：两版、两入口逐字相同的第 6 节

> 作者报告（原文）：We introduce a novel loss function and prove a new theorem about reconstruction error.
>
> 未定位到可核验公式。
>
> 上述表述不等同于公式、推导或证明本身。

| 测试版 | 本次临时 paper_id（重跑会变化） | 上传与方向精读引用 |
| --- | --- | --- |
| workflow | `paper_5200ecbb5966f381` | `math → pdf.full_text · method · p.1 · verified` |
| approach | `paper_117d312f5e6079ba` | `math → pdf.full_text · method · p.1 · verified` |

`sections[5].kind=author_report`，`evidence_fields=["math"]`；主记录和子引用均绑定本论文，quote 为冒号后完整英文句。两版均无 `formula` 信号。这里验证的是来源，不是作者的定理成立。第 5 节保留对应的 convolution 原句；第 7 节引用原文的 PSNR、SSIM、Set5、Set14，不填分数；自身局限引用第 2 页。任务引用摘要首句，等级 `partial`。两版各有 6 节非空，第 4 节的替换操作对照标为待检验推断；缺少前人工作、结果、基线等信息的第 2、3、9–12 节留空。

反向对照：原句明确为 `We propose an agent that routes each request to a search tool.` 时，第 5 节保留实际调度机制，不引入记忆流程。原文 `We define the objective L = a + b, where a is error and b is cost.` 可得到“按原式，L 是 a 与 b 的和。”变量含义保留原文。批大小、PSNR 等值、他人公式、否定定义不会触发该说明。

## 2. 摘要：原文、译文与失败回退

修复前，两版均返回以下文本，只保留英文首句：

> 中文摘要翻译/概述：`SharpSR for Image Super-Resolution` 主要研究 We study image super-resolution。 这段内容由 ScholarFlow 基于英文摘要生成，用于快速阅读入口；正式引用前仍应核对原文。

修复后，`original_en`、`external_data_sent=false`、`abstract_translation=""`。来源为各自的 `<paper_id>:abstract`，`original` 和 `text` 均为完整两句：

> We study image super-resolution. The images are reconstructed from low-resolution inputs.

提示：“英文原文，未翻译。默认本地模式不提供机器翻译。”中文、其他语言、无摘要分别显示 `original_zh`、`original_other`、`unavailable`。无密钥时，本地 PDF 解析、证据定位、分节生成、原文展示、存储和恢复均可用。由远端检索或下载新论文仍需要网络。

[test_abstract_translation_contract.py](../services/api/tests/test_abstract_translation_contract.py) 仅模拟现有 DeepSeek/OpenRouter provider 的 HTTP 响应。原文为：

> Only under low light, our model does not improve PSNR by 0.4 dB on Set5.
>
> Accuracy increases by 12%.

符合规则的模拟输出为 `translated_zh`：

> 仅在低照度下，我们的模型未能在 Set5 上将 PSNR 提升 0.4 dB。
>
> 准确率提高了 12%。

将 0.4 改为 0.5、dB 改为 ms、Set5 改成 Set14、去掉否定或限定、改为高照度、调换两组测量、篡改引文或句子编号、返回额外句子或服务超时，整段均回退完整英文原文，兼容译文字段为空。模拟调用后标记 `external_data_sent=true` 表示尝试发送；本轮测试拦截了传输，实际外部请求为零。无授权、无密钥或本地模式不发起请求。恢复记录时不重发，绑定错误和缺来源的历史译文不可提升证据等级。

仅显式启用[两个开关](../README.md#deep-paper-card)且使用受支持的 provider、默认服务地址与密钥才尝试发送；输入只含摘要句子和临时编号，不含标题、项目、笔记、补充文本或 PDF。超过 3500 字符、24 句或无法完整分句时保留原文。结构、数字、单位和部分双语限定词校验不能证明语义完全一致，可能误拒或漏检；没有实测外部服务的翻译质量。

## 3. 证据隔离和修改范围

- [paper_card.py](../services/api/src/scholarflow_api/paper_card.py)：去掉领域触发的整段断言，按原文生成信号、引用和 12 节内容。明确区分作者报告、已有工作、推断、建议和未知。否定评测不能填成已测指标；粘贴文本即使包含 `[PDF page 999]` 也没有可核验页码。选读依据不再截掉长句结尾的 `only on clean inputs`。
- [abstract_translation.py](../services/api/src/scholarflow_api/abstract_translation.py)、`direction_review.py`、`api_helpers.py`、`services/workflow_runtime.py`、`services/direction_review_service.py`：控制翻译授权和恢复，上传卡与方向卡同步导出结构与原文。重复建议降级时同步清空第 12 节，避免导出和读取不一致。
- [research_sight.py](../services/api/src/scholarflow_api/research_sight.py)、`evidence.py`、`research_memory.py`、`research_decisions.py`：分析按证据引用回查，假设和建议不能反过来认定论文方法。给卷积论文追加 Transformer 建议不再改变方法；方向记忆引用 `signal_math_pdf_1`，不用建议或译文作为出处。Gap 只取本论文限制；摘要限制即使整卡有 PDF 也是 `abstract_only / verified_full_text=false`。错误论文、错误页码、前人限制和用无关原句包装的建议均有负例。详见 [test_paper_card_evidence_boundary.py](../services/api/tests/test_paper_card_evidence_boundary.py)。没有调整科研决策评分或实验就绪规则。
- `schemas.py`、`packages/schemas/src/{api.generated.ts,index.ts}`、[PaperReaderPanel.tsx](../apps/web/src/views/PaperReaderPanel.tsx)、`artifactHydration.ts`、`styles.css`、`mockData.ts`：同步字段和历史恢复，展示可核对的原句、章节、页码和摘要状态。提供实际非空节数。CLI 仅负责服务启停与状态，没有卡片字段解析路径。
- [paper_reader_quality.spec.ts](../apps/web/e2e/paper_reader_quality.spec.ts)、[real-backend.spec.ts](../apps/web/e2e/real-backend.spec.ts)、`playwright.real.config.ts`：覆盖普通阅读与方向模式、长内容、空节、390 px 移动视口、错误来源、刷新恢复。真实后端联调用另一份本地合成 PDF，方法在第 2 页，刷新后引用仍指向第 2 页。
- 配置与文档：`.env.example`、`README.md`、[阅读协议](deep-paper-card.md)、[阶段索引](repair-prompts/README.md)及本报告。未更改阶段指令、用户库或远端配置。

## 4. 复现与验收

从仓库根目录执行专项，再按[通用回归](repair-prompts/README.md#通用回归命令)使用新的临时目录执行全量。专项包含在全量中，不叠加计数。PDF 下载测试使用受控替身，不能全局关闭其待测的下载分支。

~~~sh
sf_run=$(mktemp -d /private/tmp/sf02.XXXXXX)
env PYTHONPATH=services/api/src:services/api/tests SCHOLARFLOW_MODEL_PROVIDER=local \
  SCHOLARFLOW_ABSTRACT_TRANSLATION=0 SCHOLARFLOW_ALLOW_ABSTRACT_TRANSFER=0 \
  SCHOLARFLOW_DB_PATH="$sf_run/tests.sqlite3" .venv/bin/python -m unittest \
  test_card_source_contract test_full_text_evidence_contract test_phase3_decision_memory_contract \
  test_research_quality_smoke test_abstract_translation_contract test_paper_card_evidence_boundary
~~~

| 验证范围 | 结果 | 含义 |
| --- | --- | --- |
| 后端专项 / 全量 | 129/129；339/339 | 均 0 失败、0 跳过。含全文证据 38 项、阶段 3 记忆契约 14 项、新增三组 31 项 |
| 类型、构建、CLI | 通过、通过、3/3 | 重新生成 OpenAPI 类型；CLI 0 失败、0 跳过 |
| Playwright 模拟 API | 46/46 | 其中阅读器 14 项；0 失败、0 跳过 |
| 本地 FastAPI + worker + Chromium | 1/1 | 0 失败、0 跳过；检索候选为固定输入，实际上传、解析、存储、渲染与刷新 |
| 135 道构造题 | 135 项执行，检索、引用、拒答指标达标 | 可答 105 项 Recall@5、引用精度、可定位率均为 1，矛盾漏过率和全文误标率为 0；105 项回答状态均为 `partial`。拒答 30 项均为 `no_reliable_hit`。不能据此给出科研正确率 |
| 真实论文开发集 | 0 项执行，4 条 `generated` 待验证 | `blocked_missing_resources`，缺固定 PDF 和 `evals/real_papers/resources.local.json`，无分数。按[开发集说明](../evals/real_papers/README.md)提供匹配版本的本地资源后重跑，无需专家审核 |
| 真实外部模型 / 联网 smoke | 0 项执行 | 未授权，非本阶段验收条件；模拟响应不计入真实模型结果 |

**阶段结论：完成。** 未发现阻塞阶段 03 的依赖，未开始下一阶段。当前系统以可定位原句和有条件的解释为主，复杂排版、跨页公式、未识别的术语与隐含关系仍可能漏提。已有产物未批量重写；需按本阶段规则重新生成旧卡片，才能得到新的分节引用。
