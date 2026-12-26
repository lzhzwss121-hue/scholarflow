# ScholarFlow 分阶段修复 Prompt

给能访问仓库的代码 Agent 复制下面一段即可。每次只改阶段号；如果 Agent 没有仓库访问权限，请把本页及对应阶段文件一起发给它。阶段文件本身就是指令，不是完成报告。

```text
请在 ScholarFlow 当前工作树执行阶段 01。先完整阅读 docs/repair-prompts/README.md 和同目录下以该两位编号开头的唯一 Markdown 文件。严格按通用约束和本阶段要求实际改代码、补测试、运行验证。以现有源码和可复现实验为准。仅完成本阶段，交付修改文件、失败反例修复前后的真实输出、测试结果、未验证项和下一阶段依赖；不要自动进入下一阶段。
```

## 执行顺序

按编号执行最稳妥。先完成 01–04 再判断输出质量；不需要等到 08 才能使用本地项目。前端基础设计、[01](../phase-01-evaluation.md)、[02](../phase-02-evaluation.md)、[03](../phase-03-evaluation.md)、[04](../phase-04-evaluation.md)、[05](../phase-05-evaluation.md)、[06](../phase-06-evaluation.md) 和 [07](../phase-07-evaluation.md) 的本地验收已完成。[08](../phase-08-evaluation.md) 的离线工具已通过本地测试，真实开发集缺获准使用的固定 PDF，已验证 0/50。[09](../phase-09-evaluation.md) 的运行服务拆分已通过本地验收。[10](../phase-10-evaluation.md) 已完成前后端本地联调，包含桌面与手机截图；真实论文和外部模型效果未验证。先确认当前分支和上个阶段的交付，避免覆盖别的 Agent 正在修改的文件。

| 阶段 | 原样交给 Agent 的指令 | 最小验收条件 |
| --- | --- | --- |
| 01 · P0 | [回答与证据验证](01-rag.md) | 能回答 32.4 dB，不能拿 GPU 句或被截断的否定句冒充答案。 |
| 02 · P0 | [论文精读与翻译](02-paper-card.md) | 超分论文出现 workflow 不虚构多智能体；没翻译就标原文。 |
| 03 · P0 | [最终报告与恢复](03-report.md) | 零命中不全绿；中间文件不能顶替最终报告。 |
| 04 · P0 | [评测器可信度](04-evaluator.md) | 正确 12% 通过，错标 99%、单位错配、混合矛盾和错误引文不能通过。 |
| 05 · P1 | [科研决策与实验就绪](05-decisions.md) | 同一作品不重复佐证，未知样本量和无访问权不能 ready。 |
| 06 · P1 | [双语召回与任务检索](06-retrieval.md) | 中英文原词均可命中，同项目两个不同任务产生不同检索式。 |
| 07 · P1 | [有限自主补检](07-autonomy.md) | 依赖 03、06；有缺项才补检，修订实际生效，有预算和停止条件。 |
| 08 · P1 | [真实论文自动开发评测](08-dataset.md) | 依赖 04；目标 50–100 个可自动复核案例，缺 PDF 如实报缺口。 |
| 09 · P2 | [拆分运行服务](09-refactor.md) | 依赖 03、07；重构前后生产行为、恢复与接口一致。 |
| 10 · 联调 | [前端验收与数据联动](10-frontend.md) | 保留新版工作台，前后端真实状态、证据和导出一致。 |

## 通用约束（每一阶段都适用）

1. 先读项目本地约束、相关源码及已有测试。本文的反例来自基线 `38494bf` 附近的审查，不是当前结果。Python 路径默认从 `services/api/src/scholarflow_api/` 起算；Web 路径从 `apps/web/src/` 起算。函数已迁移就追实际调用链。先运行反例并记录，再修改；已通过则查证是否真正覆盖，避免重复实现。
2. 先加会失败的最小回归和相反的正确对照，再做最小修复。用实际解析、存储、索引、业务服务、导出和恢复；只模拟远端依赖或故障注入。禁止硬编码题目、放宽阈值骗分、删除失败测试、整体拒答或用 mock 结果替代真实执行。报告必须能定位到输入、实际输出和判定依据。
3. 标准答案、标签、参考引文和预期位置只给离线评测器，禁止流入生产检索、提示词或合成。模型不能自行批准证据、引用、贡献或就绪状态。证据链分、回答切题、事实正确性和覆盖率分开。未验证、未知、拒答、受阻、失败与成功分开；不要求专家审核或人工标注。
4. 使用临时 SQLite、合成项目与固定本地测试资源，不触碰用户现有库、私有论文或密钥。默认不联网、不调用付费模型。真实模型另经明确授权后才能运行，先 dry-run，仅限合成工具，标记 `live_provider_fixture_tools`，不能称作真实联网科研任务。缺资源则列出缺什么、哪些步骤能跑、如何恢复。不要为测试重置工作树、删用户数据、修改远端配置或强推。
5. 接口变化同步 Python、OpenAPI、`packages/schemas`、前端、CLI、产物恢复与文档；历史记录缺字段保守降级。沿用新版工作台，不重写无关页面。每阶段提交证据后停止；依赖失败不要擅自越阶段。

## 通用回归命令

在仓库根目录执行，假设已有 `.venv` 和 Node 依赖。每轮新建临时目录；先按阶段用 `-p 'test_文件名.py'` 跑针对性回归，再执行受影响的全量检查。前端测试需允许本机监听；若端口已有其他服务，不得复用不明服务或擅自关闭。

```sh
sf_run=$(mktemp -d /private/tmp/sf-check.XXXXXX)
env PYTHONPATH=services/api/src SCHOLARFLOW_MODEL_PROVIDER=local SCHOLARFLOW_DB_PATH="$sf_run/tests.sqlite3" .venv/bin/python -m unittest discover -s services/api/tests -p 'test_*.py'
npm run check
npm run test:cli
npm run build
env SCHOLARFLOW_DB_PATH="$sf_run/rag.sqlite3" npm run eval:rag -- --report-dir "$sf_run/rag"
env SCHOLARFLOW_DB_PATH="$sf_run/web.sqlite3" PLAYWRIGHT_OUTPUT_DIR="$sf_run/results" PLAYWRIGHT_HTML_OUTPUT_DIR="$sf_run/report" npm run test:e2e
env SCHOLARFLOW_ACCEPTANCE_ROOT="$sf_run/real" SCHOLARFLOW_DB_PATH="$sf_run/real/scholarflow.sqlite3" npm --workspace @scholarflow/web exec -- playwright test --config=playwright.real.config.ts
```

构造题回归、真实论文自动开发集、本地真实后端配合合成论文、外部模型配合合成工具是四类不同证据。分别列运行条数、通过、失败、跳过、未执行及原因，不合成一个“科研准确率”。输出最后写明本阶段结论：完成 / 部分完成 / 受阻，以及阻塞下一阶段的事项。
