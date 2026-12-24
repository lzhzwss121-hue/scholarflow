# ScholarFlow

面向 AI 研究者的中文、local-first、证据感知科研工作流。

ScholarFlow 将“输入研究方向”推进为一条可持续的研究流程：检索论文、阅读证据、建立项目记忆、分析研究空白，并生成可核验的实验计划。它不是论文搜索框，也不会把摘要包装成全文结论。

默认入口称为 **Bounded Research Agent**：用户确认后，支持动作选择的模型可在预算和工具白名单内执行 Observe → Reason → Act。本地模型或服务不可用时走固定、可恢复的工具图；非法动作直接停止。证据等级、引用完整性、状态机、拒答和 Experiment readiness 由确定性代码决定。

模型可在原任务约束内选择补检。例如首轮摘要只给出 SwinIR 在 Set5 ×4 的 PSNR，可以只补查同条件下的 SSIM。检索记录区分首检、补检、失败重试，显示实际新增覆盖、未答项、冲突、修订是否采纳和执行。仅命中摘要不等于核实全文，也不表示实验已就绪。参见[阶段 07 五组对照](docs/phase-07-evaluation.md)。

Agent 面板区分中间文件、草稿与最终报告。同一标签页刷新时按项目和运行编号读取状态，不自动重跑。只有 `report_status=final` 才返回正式报告；`draft` 表示尚未发布，`missing` 表示未生成，`unknown` 表示归属或快照无法核实。**有报告不等于研究成功**：例如零命中也可以生成 `partial` 报告，请分别核对证据与实验就绪状态。详见[报告与恢复验收](docs/phase-03-evaluation.md)。

![ScholarFlow 研究工作台（模拟项目）](docs/assets/scholarflow-workbench.png)

[手机界面预览](docs/assets/scholarflow-mobile.png) · [分阶段修复 Prompt 与回归标准](docs/repair-prompts/README.md)

> ScholarFlow v0.1.0 是 local-first 公开预览版。无需模型 API Key 即可启动；真实论文检索和开放 PDF 下载仍需要网络。

## 核心工作流

```mermaid
flowchart LR
  A["研究方向"] --> B["arXiv / OpenAlex 检索"]
  B --> C["Direction Review"]
  C --> D["Deep Paper Card"]
  D --> E["Paper Memory / RAG"]
  E --> F["Gap Board"]
  F --> G["Experiment Plan"]
```

| 能力 | 当前实现 |
| --- | --- |
| 文献检索 | 从 arXiv、OpenAlex 检索、去重并排序，不用 demo 数据伪装真实结果 |
| 方向阅读 | 每轮阅读最多 10 篇强/中相关论文，最多 3 轮，持续更新方向理解 |
| Deep Paper Card | 基于可见证据生成 12 项阅读提纲，并标注字段级证据状态 |
| Research Memory / RAG | 在当前项目内检索论文记忆或原文片段，回答保留 citation 与拒答边界 |
| Gap Board | 从 limitation、失败模式、评测缺口和跨论文冲突中整理候选研究空白 |
| Experiment Plan | 围绕 claim、dataset、metric 和 baseline 生成复现或验证计划 |

## 证据边界

ScholarFlow 区分四种证据等级：

| 等级 | 含义 |
| --- | --- |
| `metadata_only` | 只有标题、作者、年份等元数据 |
| `abstract_only` | 已获得摘要，但未成功解析完整 PDF |
| `supplemental_text` | 用户补充文本，未通过 PDF 来源与解析验证 |
| `full_text` | PDF 文本已通过来源、解析状态和最小文本量校验 |

发现 `pdf_url` 或出现 `status=extracted` 都不能单独证明已读取全文；只有统一 evidence qualification 同时为 `level=full_text` 和 `verified=true` 才属于已验证 PDF 全文。扫描件、加密文件或没有文本层的 PDF 当前无法通过 OCR 处理。

原文 RAG 采用项目隔离的 chunk 索引、关键词与向量混合检索、相关性门槛和 claim-level citation 校验。没有可靠证据时返回 `no_reliable_hit`，而不是补写一个看似完整的答案。

> Citation 和证据质量分只说明“输出能否定位到当前证据”，不代表论文结论正确，也不能替代阅读全文、同行评审或复现实验。

## 快速开始

### 1. 环境要求

| 工具 | 要求 |
| --- | --- |
| Node.js | `^20.19.0` 或 `>=22.12.0`，推荐 Node.js 24 LTS |
| npm | `>=10` |
| Python | `>=3.11`，推荐 3.11 或 3.12 |
| Git | 较新版本 |

支持 macOS、Linux 和 WSL2。原生 Windows 尚未完成完整验证，建议使用 WSL2。

### 2. 安装

```bash
git clone https://github.com/lzhzwss121-hue/scholarflow.git
cd scholarflow

npm ci

python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r services/api/requirements.txt

cp .env.example .env
npm run db:init
```

默认配置不需要模型 API Key。OpenAlex 匿名额度较小，长期使用建议在 `.env` 中配置免费的 `OPENALEX_API_KEY`。

### 3. 启动

终端 A：启动 API。

```bash
cd scholarflow
source .venv/bin/activate
npm run dev:api:reload
```

终端 B：启动 Web UI。

```bash
cd scholarflow
npm run dev:web
```

打开：

- Web UI：<http://127.0.0.1:5173/>
- OpenAPI：<http://127.0.0.1:8000/docs>

检查 API：

```bash
curl -fsS http://127.0.0.1:8000/health
```

预期返回：

```json
{"status":"ok","service":"scholarflow-api","version":"0.1.0"}
```

停止服务时，在两个终端中分别按 `Ctrl+C`。

## 推荐使用顺序

1. 创建研究项目，并输入一个具体问题或方向。
2. 检查检索结果是否与方向一致。
3. 运行 Direction Review，获得第一轮方向理解。
4. 打开 Paper Card，核对 PDF 状态与 12 项阅读提纲。
5. 在 Paper Memory 或原文 RAG 中针对已读论文提问。
6. 查看 Gap Board，排除证据不足的伪 gap。
7. 生成 Experiment Plan，再补齐代码、数据、算力和停止条件。

推荐输入：

```text
多模态大模型在视觉问答中的证据忠实性评估
RAG 系统中 citation faithfulness 的自动评估方法
医学图像分割中 prompt learning 的跨域泛化问题
```

避免只输入“AI”“大模型”或“图像”等过宽关键词。

## Deep Paper Card

每张 Paper Card 围绕以下问题组织：

1. 研究问题与背景
2. 已有研究与不足
3. 作者思路路径重建
4. 核心 intuition
5. 方法 pipeline
6. 数学与理论
7. 实验与 claim 验证
8. Takeaways
9. 最脆弱假设
10. 最小复现实验
11. 反例设计
12. 非增量 follow-up idea

12 节是目录，不代表已经取得 12 项证据。点击“查看本节原文”可核对论文、来源、章节和可用的 PDF 页码。作者报告、已有工作、系统推断和建议实验分开显示；未定位到公式不代表论文没有公式。缺失内容保留为空，补充文本不视为已验证 PDF。完整协议见 [Deep Paper Card Protocol](docs/deep-paper-card.md)，示例与验证范围见[阶段 02 验收](docs/phase-02-evaluation.md)。

摘要默认展示原文，无需密钥。可选英文摘要翻译需要同时将下表两个开关设为 `1`，选择 `deepseek` 或 `openrouter` 并配置相应密钥和默认服务地址。启用后，生成单篇卡片和方向精读时可能逐篇把英文摘要各句及临时编号发往外部服务并产生费用；请先确认有权发送。不会把项目标题、笔记、补充正文或 PDF 随翻译请求发送。失败或规则校验不通过时回退原文；译文只辅助阅读，不作为论文证据。

## RAG 与研究记忆

ScholarFlow 提供两条互不覆盖的查询通道：

- **Paper Memory**：检索结构化 Paper Card、Research Sight 与方向记忆。
- **原文 RAG**：检索摘要或已验证 PDF chunk，并返回可定位 citation。

原文 RAG 的主要流程：

```text
论文摘要 / 已验证 PDF
  -> 项目级 chunk 索引
  -> 关键词 + 向量混合检索
  -> 相关性过滤
  -> 证据受限回答
  -> citation 与 claim 校验
```

默认召回和回答均在本地运行：SQLite FTS5/BM25 负责词法召回，本地 lexical hash 只作为词面通道，回答只摘录命中证据。Lexical hash 不是语义 embedding。需要更强的语义检索或综合回答时，可以在后端环境变量中显式启用远程 provider；启用后，选中的文本或查询会发送给第三方服务。

中文原词、连续双字词和英文别名用于召回；同一个科学概念只计算一次覆盖率。Agent 文献检索和方向精读优先使用当前任务中可识别的公开主题，记忆方向键单独保存。可在工作台展开检索记录核对主检索式、扩展、来源、回退原因及概念缺口。如果无法安全提取主题，请明确写出公开研究对象和指标，或使用手动检索。见[阶段 06 双语检索与跨轮记忆实测](docs/phase-06-evaluation.md)。

### RAG 评测证据边界

回答采用完整原句并记录每个引用内的字符范围（Unicode 码点，左闭右开）。`quality_assessment.dimensions` 分开报告主张可追溯性、回答相关性、引文忠实性、问题覆盖和事实正确性。没有独立参考答案时，正确性是 `unknown`。检索命中但没有足够的回答依据时，保留候选引文和未答项，返回 `partial / no_answer`；这与没有可靠命中时的 `no_reliable_hit` 不同。

Memory 的 `query_coverage` 区分记忆篇数、原文片段数、检索词覆盖及有直接证据的回答维度。判断是否答完看 `answer_status`，不能只看 `coverage` 或 `reliability_status`。旧记录缺少验证信息时，请重新查询以获得新评估。参见[阶段 01 实测和复现方法](docs/phase-01-evaluation.md)。

`npm run eval:rag` 保留固定的 135-case 构造型 regression contract（105 个可回答问题、30 个应拒答问题）。该数据只检查检索、citation、拒答、矛盾和证据等级代码回归；即使指标为 `1.0`，也不代表真实论文问答准确率、科研结论真实或专家 gold 表现。

读 v4 离线报告时，先看来源校验（通过数 / 候选数），再看 `execution_coverage`（已执行 / 已验证）。`scoring_status=complete` 只表示评分过程完成。`final_answer_correct` 以实际执行的输出为分母，检查整份回答和引用绑定；没有可评分输出时为 `null`。例如[阶段 04 合成 PDF 验收](docs/phase-04-evaluation.md)中，2/2 已执行，但整份答案只有 1/2 通过。

离线报告将以下证据层级完全分栏：

- `constructed_fixture`：固定构造回归数据。
- `development_benchmark`：可自动生成候选，但只有固定来源、版本、SHA-256、页码、短证据片段、比较器和拒答条件通过确定性校验的 `validated` 案例才进入开发指标。它不要求专家字段，也不代表真实科研准确率。
- `expert_labelled_optional`：可选的双人审核与裁决扩展；为空或未配置时显示 `not_configured`，不阻塞默认开发评测。
- `live_external_smoke`：只检查当前 arXiv 等外部连接，必须独立运行和报告。

真实论文 schema、开发案例、固定资源 manifest 和可选高级审核规则见 [`evals/real_papers/`](evals/real_papers/README.md)。当前开发数据为 **validated 0/50**：4 条候选仍是 `generated`，因为仓库不提交 PDF，尚未用本地固定资源验证。默认 real-paper 运行完全离线；缺失资源时报告 `blocked_missing_resources`，不会改用摘要、网络结果或 schema fixture。

阶段 08 已提供[离线生成、复核与两轮复跑说明](evals/real_papers/README.md#generate-offline)。先按[示例](evals/real_papers/resources.local.example.json)准备获准使用的本地固定 PDF 清单。生成器只读清单中的文件，不下载论文。已有候选可以跳过生成，直接校验原文件。

```bash
sf_eval=$(mktemp -d /private/tmp/sf-dev-eval.XXXXXX)
manifest=evals/real_papers/resources.local.json
npm run eval:rag:dataset -- generate --resources "$manifest" --target 75 --output "$sf_eval/generated.json"
npm run eval:rag:dataset -- validate --cases "$sf_eval/generated.json" --resources "$manifest" --output "$sf_eval/validated.json"
```

也可以由默认评测命令串联“确定性校验 → PDF ingestion → RAG prediction → evaluator”。它分别输出构造、开发、可选专家与 live 状态：

```bash
SCHOLARFLOW_DB_PATH="$sf_eval/eval.sqlite3" \
  npm run eval:rag -- \
  --real-dataset "$sf_eval/generated.json" \
  --real-resources "$manifest" --report-dir "$sf_eval/report"
```

若显式提供 prediction，开发 evaluator 只接受 `prediction_source="offline_system_run"`，并只评分 `validated`/`maintainer_verified` 案例；`generated`、`invalid`、`disabled` 均排除。`cases.unreviewed.json` 仅保留旧入口兼容，默认命令不再使用它。`predictions.schema-fixture.json` 只用于 evaluator 单元合同，不是系统表现、开发 gold 或专家 gold。

Real-paper 答案通过 `answer_expectation` 选择确定性比较器（精确/规范化文本、数值、数值与单位、布尔、类别、无序集合、必要事实槽或拒答），并分别报告格式、值、单位、条件、引用绑定和最终正确性。最终答案正确必须同时通过内容与引用绑定。旧案例只有 `gold_claim` 时仍可读取，但只保守映射为 `normalized_text`，对合理改写的比较精度有限；该兼容模式不得被解释为语义裁判。

Live external smoke 使用独立命令：

```bash
npm run eval:rag:live -- --report-dir /private/tmp/scholarflow-rag-live-smoke
```

外部请求失败时报告保持 `partial`/`blocked`，不会自动替换为 fixture 后仍声称 live 成功。

### Bounded Agent 真实 Provider smoke

真实模型控制循环使用独立、默认关闭的 runner。它只把无隐私合成项目和确定性
fixture 工具结果发送给 DeepSeek 或 OpenRouter，用于验证计划、受限 Action、
PlanRevision、durable checkpoint 恢复和最终模型表达；它不会访问 arXiv、OpenAlex
或论文 PDF，报告必须标记为 `live_provider_fixture_tools`，不能称为
`live_external_research`。

不带确认参数时只生成 dry-run 清单，不构造 Provider 或发送请求：

```bash
npm run eval:agent:live -- \
  --provider deepseek \
  --max-model-calls 12 \
  --max-tokens 6000 \
  --timeout 40 \
  --output /private/tmp/scholarflow-bounded-agent-deepseek.json
```

只有 API key 已存在于后端环境变量、操作者再次明确授权并增加
`--confirm-live` 后，runner 才允许真实请求。输出和隔离 SQLite 都写入
`/private/tmp`；报告不保存请求头或 key，并在结束后扫描报告、数据库和结果
artifact。模型与 endpoint 采用 fail-closed allowlist，普通单元测试只使用本地
mock Provider，因此该 smoke 不属于普通 CI。

验收分别检查控制流、逐字摘录与引文绑定、敏感信息扫描。记录了修订不等于已采纳；还需核对实际执行顺序。显式实跑若有缺项、未执行或未通过，命令返回非零。脚本注入的模型标记为 `provider_mode=injected`，不计作外部调用。

## Gap Board 与 Experiment Plan

Gap Board 分别展示来源记录和独立作品数。同一项研究在 arXiv 和 OpenAlex 各有一条记录时，保留两处引用，但只算一项研究。仅凭标题不能证明两项工作相同或独立。版本结论冲突时保留双方原文，并降低判断等级。

- `true_gap`：至少两项独立工作的可定位全文支持同一具体失败模式，一致性达标且无冲突。它仍是候选缺口，不是新颖性证明。
- `engineering_gap`：具有工程价值，但研究新颖性或证据强度不足。
- `pseudo_gap`：表述宽泛、证据不足或被已有工作覆盖。

Experiment Plan 的状态包括：

- `ready`：同一论文的主张、数据集、基线、指标有全文依据，本项目提交的必要执行条件均通过检查。
- `partial`：全文锚点合格，但本项目尚有执行条件缺失、无权限或互相冲突。
- `blocked`：缺少合格的全文锚点，或无法满足用户的硬约束。

在实验计划中展开“录入项目执行条件”，核对绑定论文，填写访问方式、核验记录、样本量、预算和阈值等，选择“保存并重新评估”。仅填非敏感的测试结果和记录编号，切勿粘贴凭据。留空代表未知。条件按项目保存，换论文不会自动套用。可将访问状态改为“明确无权限”或清空已存条件后重新评估。

论文作者的配置不表示本项目拥有相同资源。系统只检查所填记录的内容和一致性，不会联网核验权限、下载数据集或训练模型。详见[阶段 05 验收与接口约定](docs/phase-05-evaluation.md)。

## 技术架构

```text
apps/
  web/                  React + Vite 前端
  cli/                  本地服务与工作区 CLI
services/
  api/                  FastAPI、SQLite、检索与科研工作流
packages/
  schemas/              前后端共享 TypeScript 类型
docs/                   架构与阅读协议
examples/workflows/     公开示例
```

| 层级 | 技术 |
| --- | --- |
| 前端 | React、Vite、TypeScript |
| 后端 | FastAPI、Pydantic |
| 数据 | SQLite、本地 artifact |
| 检索 | arXiv、OpenAlex、开放 PDF |
| 可选模型服务 | OpenRouter、DeepSeek；默认使用本地确定性模式 |

更多设计说明见 [Architecture](docs/architecture.md)。

## 常用配置

复制 `.env.example` 后，大多数配置可直接使用：

| 变量 | 默认值 | 作用 |
| --- | --- | --- |
| `OPENALEX_API_KEY` | 空 | 提高 OpenAlex 可用额度 |
| `SCHOLARFLOW_MODEL_PROVIDER` | `local` | Plan/action provider：`local`、`openrouter` 或 `deepseek` |
| `SCHOLARFLOW_ABSTRACT_TRANSLATION` | `0` | 启用英文摘要机器翻译，仍需单独允许外发 |
| `SCHOLARFLOW_ALLOW_ABSTRACT_TRANSFER` | `0` | 允许向所选服务发送摘要句子；单独开启不会发起翻译 |
| `SCHOLARFLOW_AGENT_MAX_STEPS` | `8` | Bounded Research Agent 的最大工具步数 |
| `SCHOLARFLOW_AGENT_MAX_REPLANS` | `2` | 失败后允许的最大受限重规划次数 |
| `SCHOLARFLOW_AGENT_MAX_RUNTIME_SECONDS` | `900` | 单次执行累计运行时间上限 |
| `SCHOLARFLOW_AGENT_MAX_MODEL_CALLS` | `8` | 包含计划与逐轮决策的模型调用上限 |
| `SCHOLARFLOW_AGENT_MAX_COST_USD` | 空 | 可选费用上限；provider 未报告费用时不伪造估算 |
| `OPENROUTER_API_KEY` | 空 | 可选的 OpenRouter Workflow/RAG 服务 |
| `DEEPSEEK_API_KEY` | 空 | 可选的 DeepSeek Workflow 建议服务 |
| `SCHOLARFLOW_DB_PATH` | `services/api/.data/scholarflow.sqlite3` | 手动启动模式的数据库路径 |
| `SCHOLARFLOW_AUTO_FETCH_PDF` | `1` | 自动获取开放 PDF |
| `SCHOLARFLOW_PDF_MAX_BYTES` | `20971520` | PDF 下载与上传上限 |
| `SCHOLARFLOW_RAG_EMBEDDING_PROVIDER` | `local` | `local`、`openrouter` 或 `disabled` |
| `SCHOLARFLOW_RAG_GENERATION_PROVIDER` | `local` | `local`、`openrouter` 或 `disabled` |

不要提交真实 API Key；`.env` 已被 `.gitignore` 排除。完整参数和说明见 [.env.example](.env.example)。

## 开发命令

| 命令 | 作用 |
| --- | --- |
| `npm run dev:web` | 启动前端 |
| `npm run dev:api:reload` | 启动支持热重载的后端 |
| `npm run db:init` | 初始化数据库 |
| `npm run check` | TypeScript 与 CLI 检查 |
| `npm run build` | 构建前端和共享包 |
| `npm run test:e2e` | 运行 mocked API 的 Playwright smoke |
| `npm run health:api` | 运行后端导入与 health 函数 smoke |

运行后端测试：

```bash
source .venv/bin/activate
PYTHONPATH=services/api/src python -m unittest discover \
  -s services/api/tests -p "test_*.py"
```

## 可选：CLI 后台启动

安装依赖并配置 `.env` 后，可以用 CLI 同时管理前后端：

```bash
npm --workspace @scholarflow/cli run start -- init
npm --workspace @scholarflow/cli run start -- start
npm --workspace @scholarflow/cli run start -- status
npm --workspace @scholarflow/cli run start -- stop
```

CLI 默认使用 `~/.scholarflow/cache/scholarflow.sqlite3`，手动 npm 模式默认使用 `services/api/.data/scholarflow.sqlite3`。两种启动方式使用不同数据库，切换后看不到原项目通常不是数据被删除。

## 本地数据与隐私

ScholarFlow 默认绑定 `127.0.0.1`，当前没有用户认证或多租户隔离，请勿直接暴露到公网。

- 项目、论文、Paper Card、RAG chunk 和 artifact 主要保存在本地 SQLite。
- 论文检索会把检索词发送给 arXiv/OpenAlex。
- 开放 PDF 只允许从不含凭据的公开 HTTP/HTTPS URL 下载：下载前会解析全部 A/AAAA
  地址并拒绝任意非公网结果；每次重定向也会在连接下一跳前重新验证，HTTPS 不允许
  降级到 HTTP，且单次下载最多跟随 5 次重定向。
- 本地 PDF 原文件不落盘，但提取出的证据文本会写入 SQLite。
- 只有后端显式启用且存在有效 key 的远程 provider 才会发送相关输入；前端不能选择 provider。
- 模型调用只保存 provider、model、purpose、prompt version、时间、延迟、状态和 fallback 原因等非敏感审计字段。
- API key 不写入前端、SQLite、Artifact 或日志。

这些检查用于降低开放 PDF 下载的 SSRF 风险，但不应被描述为“完全消除 SSRF”。
DNS 校验与底层 socket 建立连接仍是两个时点，攻击者控制权威 DNS 时可能尝试 DNS
rebinding。生产部署仍应配合出站网络策略，禁止 API 进程访问内网和云元数据服务。

请勿提交 API Key、本地数据库、未公开论文、日志、私人研究笔记或未发表实验结果。更多说明见 [Security Policy](SECURITY.md)。

## 常见问题

<details>
<summary><code>npm ci</code> 出现 <code>EBADENGINE</code></summary>

Vite 要求 Node.js `^20.19.0` 或 `>=22.12.0`。升级到受支持版本，推荐 Node.js 24 LTS。

</details>

<details>
<summary>出现 <code>No module named uvicorn</code>、<code>dotenv</code> 或 <code>pypdf</code></summary>

确认已激活 `.venv`，然后重新安装后端依赖：

```bash
source .venv/bin/activate
python -m pip install -r services/api/requirements.txt
```

</details>

<details>
<summary>前端能打开，但显示 API 离线</summary>

前端和后端需要分别启动。先检查：

```bash
curl -fsS http://127.0.0.1:8000/health
```

若连接失败，请在已激活 `.venv` 的终端中重新运行 `npm run dev:api:reload`。

</details>

<details>
<summary>没有 API Key 能否运行？</summary>

可以。默认 Bounded Research Agent 在 local provider 下使用确定性工具图 fallback；如果后端选择了 OpenRouter/DeepSeek 但没有 key，UI 会明确显示 local fallback。论文检索仍需要连接 arXiv/OpenAlex。

</details>

<details>
<summary>为什么有 PDF 链接，证据仍是 <code>abstract_only</code>？</summary>

PDF URL 可能无法访问，文件也可能超过 20 MiB、加密、损坏、没有文本层，或解析出的有效正文不足。查看页面上的具体失败原因，也可以上传带文本层的本地 PDF。

</details>

<details>
<summary>检索为空或出现 OpenAlex 429</summary>

使用更具体的关键词、稍后重试，或配置免费的 `OPENALEX_API_KEY`。ScholarFlow 会显示降级 warning，不会用旧 demo 结果填充本次检索。

</details>

## 项目文档

- [架构说明](docs/architecture.md)
- [Deep Paper Card Protocol](docs/deep-paper-card.md)
- [示例工作流](examples/workflows/README.md)
- [Roadmap](ROADMAP.md)
- [贡献指南](CONTRIBUTING.md)
- [Release Notes](docs/release-notes/v0.1.0.md)

## 贡献与许可证

欢迎通过 Issue 或 Pull Request 改进检索质量、证据追踪、论文阅读、研究决策和中文交互。提交前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。

本项目采用 [MIT License](LICENSE)。
