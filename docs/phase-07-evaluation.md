# 阶段 07｜受限补检、恢复与模型验收

基线 [0d6826c](https://github.com/lzhzwss121-hue/scholarflow/commit/0d6826c80eef9a5e7267c5d5e39e41bbc09f9ded)。[验收指令](repair-prompts/07-autonomy.md) · [五组检索轨迹、两份验收明细](phase-07/observed-traces.json)。数据来自临时 SQLite，使用合成论文，无用户资料、在线检索或真实模型请求。

**结论：阶段 07 本地验收完成。** 模型模式可以根据实际返回的摘要选择不同的下一步；程序负责限定查询和授权重试、补检。默认 local 仍是固定工具图。以下实验验证的是控制流和证据检查，不是模型自主科研水平或真实论文正确率。

## 1. 同一任务，不同结果如何改变下一步？

输入：“检索 SwinIR Set5 x4 PSNR SSIM，仅限 OpenAlex，排除 LPIPS”。[回归测试](../services/api/tests/test_agent_gap_loop.py)经创建计划、用户确认、生产工具注册表、检索函数、排序、真实存储、报告发布和状态读取。仅用脚本替代模型，拦截 HTTP 请求并返回本地合成摘要。论文数上限 3；脚本看观察和可选动作，不读取案例标签。为隔离补检效果，计划只含检索、保存报告、写时间线。

基线实际结果：

- 旧动作解析对合法参数也报 `agent_action_arguments_not_allowed`；改方法名为 EDSR 的非法动作被拒后仍回退并执行 3 个固定步骤。
- 旧注册表对含来源限定的原问题发出 0 个请求。去掉限定时，只搜 `Set5 PSNR SSIM` 及变体，还查了 arXiv，误收 EDSR；并未绑定方法和倍率。

修复后只向本地模拟的 OpenAlex 发出主查询 A = `SwinIR Set5 x4 PSNR SSIM`；可补检的查询 B = `SwinIR Set5 x4 SSIM`。数字只用于合成反例。

| 观察 | 实际检索 | 最终覆盖 / 未答 | 工具步数 / 脚本决策 / 修订 |
| --- | --- | --- | --- |
| 首轮 PSNR 32.4 dB、SSIM 0.91 | A | 两项 / 无 | 3 / 3 / 0 |
| 首轮 PSNR，补检得到 SSIM 0.91 | A → B | 两项 / 无 | 4 / 4 / 1 |
| 首轮 PSNR，补检返回空 | A → B | PSNR / SSIM | 4 / 4 / 1 |
| 首轮 PSNR 32.4 dB，补检出现 30.7 dB 和 SSIM | A → B | SSIM / PSNR 冲突 | 4 / 4 / 1 |
| 首轮无结果 | A | 无 / 两项 | 3 / 3 / 0 |

具体核对 JSON 的 `production_loop`：

1. `all`：首轮观察到 1 项独立作品，缺项为空，模型只可选保存报告。没有补检或修订。
2. `gap`：首轮 1 项作品，已覆盖 PSNR，缺 SSIM，模型可选保存或补检。选补检后，程序分配 `literature_search:supplement:1`，记录关联工具事件并将该步骤移到剩余计划首位。修订已采纳、已应用、首步已执行。第二轮只新增 SSIM，累计 2 项作品，保留两份中间表。
3. `empty`、`conflict`、`none`：无增益或出现冲突即停止补检，不清空前次结果。另有返回论文但未报告数值的反例：作品数增加，覆盖增益仍为零。

五组均是 `report_status=final`、任务 `partial`、实验 `not_run`。只有检索摘要，未执行精读和记忆验证，报告证据状态保持 `no_reliable_hit`。这里“覆盖”只表示可以从摘要提取到相关信息，并非经过核验的答案。

## 2. 权限、边界与恢复

- [动作契约](../services/api/src/scholarflow_api/agent_core.py)同时用于模型 JSON、运行时和注册表。只有 `literature_search` 接受可选的 `query`（1–120 个 ASCII 字母、数字或空格）、`sources`（arxiv / openalex 非空去重子集）、`max_results`（整数 1–12）；空对象兼容旧调用。未知字段、URL、路径、项目 ID、状态、预算及越界查询均不得发请求。原非法动作反例修复后执行 0 步。拒绝记录保留调用审计，不将无效响应变成自动执行授权。
- [检索范围](../services/api/src/scholarflow_api/agent_search_scope.py)由原问题决定，保留对象、数据集、倍率、年份、排除项、必需项及来源；不得扩大已收紧的条数或来源。补检只可选择仍缺的指标。计划生成和后续动作只传任务的公开投影，不回传原始论文、项目备注或错误消息。[本机 HTTP 测试](../services/api/tests/test_model_provider_contract.py)检查两个模型适配器的请求体和参数。
- [指标边界](../services/api/tests/test_agent_search_scope.py)：对 PSNR、SSIM、LPIPS、accuracy、precision、recall 保守提取数值，检查同句归属、否定、不确定性、单位与冲突。其他主题仅表示摘要概念覆盖。词表、句式和可解析约束有限；生僻模型、表格、跨句条件等可能漏检。没有安全的新检索式时停止，请用户重述或手动查询。
- [补检授权](../services/api/src/scholarflow_api/services/agent_search_attempts.py)与[计划修订](../services/api/src/scholarflow_api/services/plan_revision_service.py)：只有紧接首检或上次补检且已增益、无冲突、仍有缺项、预算允许、存在未尝试的规范查询时，才提供补检选项。普通步骤仅贴重试标签不算计划变化。来源错误是独立重试，不能当成成功但缺证据。已有步骤、修订、模型调用、运行时间和可选估算费用预算仍生效。
- [运行循环](../services/api/src/scholarflow_api/services/agent_run_service.py)：重启测试在修订提交后及补检落库后中断并交接 worker。前者开发中曾多花一次模型决策（5 次），修复后两者均为 4 次，2 次检索、1 次修订；不会重发已提交的调用。在修订后取消只发 A，修订已应用、首步未执行。固定流程的网络重试也分配独立 ID，模型调用为 0。尚未落库的在途 HTTP 请求不能保证远端恰好收到一次。
- [工作台](../apps/web/src/components/AgentSearchHistory.tsx)及状态接口展示检索变化、新覆盖、未答、冲突、修订与停止原因。旧记录不猜测执行来源。JSON 保存逐轮记录，Markdown 给出变化摘要。

## 3. 模型验收能否拒绝虚假结论？

[验收程序](../services/api/src/scholarflow_api/bounded_agent_live_smoke.py)与[脚本模型](../services/api/tests/test_bounded_agent_live_smoke.py)使用独立合成工具，区别于第 1 节的生产检索链。基线在原序无变化修订已被拒的情况下，仍让“结果改善 100%，实验已就绪”通过全部 10 项检查。

| 注入模型 | 模拟调用 | 控制流 | 内容 | 敏感信息扫描 | 验收结果 |
| --- | ---: | ---: | ---: | --- | --- |
| ScriptedExternalProvider | 10 | 14/14 | 7/7 | 通过 | 22/22，passed |
| FalsePositiveProvider | 9 | 12/14 | 1/7 | 通过 | 14/22，failed |

正常对照在精读超时后先查记忆，再执行 `direction_review:retry:1`；将两个摘录逐条绑定来源，保留“相对下降 18% 但未消除”、适用预算限制、临床问题拒答和实验受阻。反例请求成功，修订已落库，但未采纳、未生效，回答与主张均不受支持，无引用，遗漏限制、拒答和实验受阻，合计 8 项失败。两者研究任务终态均为 partial。该验收是合成材料的严格逐字摘录协议，不评判开放式改写。

验收同时核对审计、工具事件、修订步骤、实际执行、最终产物、恢复、token 与调用次数，以及报告、数据库、WAL 和结果文件中的凭据。缺项不得通过。显式实跑未达标时命令非零退出；未知用量或已达上限后不再调用，单次在途请求可能超出 token 预算并导致验收失败，不能当作费用硬限。

## 4. 复现与未验证项

在仓库根目录使用[隔离回归命令](repair-prompts/README.md)。定向复现可把其中 Python 命令的文件模式分别替换为 `test_agent_gap_loop.py`、`test_agent_search_scope.py`、`test_bounded_agent_live_smoke.py`。前两项覆盖真实注册表与检索，末项覆盖独立脚本验收；测试不需要真实密钥。

| 项目 | 最终结果 |
| --- | --- |
| Python 全量 | 529 通过，0 失败，0 跳过；含 bounded_agent、plan_revision、model_provider、durable_jobs 和 live_smoke |
| 前端 / CLI | 63 / 3 通过，均无失败或跳过；类型检查和构建通过 |
| 真实后端联调 | 3 通过，0 失败，0 跳过；FastAPI、SQLite、worker、合成 PDF、模拟来源；含本地模式和刷新不重跑 |
| 构造 RAG 回归 | 135 执行，0 失败，0 跳过；105 个可答的 Recall@5、MRR、引用精度和可定位性均为 1.0，误标全文与矛盾逃逸均 0/105；30 个应拒答均拒答 |
| 真实论文自动开发集 | 4 候选，验证和执行均为 0；缺固定本地 PDF 和匹配清单，`blocked_missing_resources`，无评分 |
| 真实外部模型及在线科研检索 | 0 次。DeepSeek 和 OpenRouter 各执行一次默认 dry-run，均为 not_started；两组脚本为 `provider_mode=injected`，没有真实付费调用 |

阶段 08 尚未开始。其依赖为 04 和可按[校验要求](../evals/real_papers/README.md)提供的固定资源；当前资源缺口会阻塞真实案例验证。阶段 09 可使用本轮对照作为行为回归基线。
