# 阶段 10｜前端与科研结果联调验收

**结论：本地联调完成。** 基线 [1dba018](https://github.com/lzhzwss121-hue/scholarflow/commit/1dba018f119e8b3fc26d076f44613f34e44f6a11)。这次验收覆盖前端、真实 FastAPI、worker、SQLite、PDF 解析、检索与报告下载。输入为合成项目、本地固定文献源和三页测试 PDF，不包含真实论文开发集或外部模型的正确率。

## 样例：从提问到核对第 3 页

1. 在新临时库中创建项目。两路本地模拟索引返回 12 条记录、10 个不同标题；上传测试文件 `verified-paper.pdf`。页面显示 PDF 已解析、12/12 段已生成，但第 6 节仍写“未定位到可核验公式”。重载后英文摘要保留“未翻译”。
2. 提问“Set5 的 PSNR 是多少？”。本机摘录返回 **Set5 PSNR is 32.4 dB.**，不是紧随其后的 GPU 实现说明。检索面板显示索引范围 24 段、FTS 候选 1 段、返回 1 段。回答状态为部分回答，侧栏为 `partial`。
3. 主张 01 → 键盘 Enter 激活“查看证据 1” → 焦点落到当前论文 `results:p.3:chunk-8`。测试核对响应中的论文 ID、引用 ID、绑定的 quote span、页码和浏览器实际高亮。方法是 `exact_quote`；论文版本未记录，`pypdf.v1` 是解析器版本。逐字一致不等于事实已证实，无标准答案时标“事实正确性未评估”。
4. 提问与论文无关的 Kepler-999 行星周期，页面显示“当前原文索引无法可靠回答”。不能满足约束的实验计划为 `blocked`。

同一轮真实后端 Chromium 截图，未拼接。第一组为阅读位置，第二组为键盘定位后的位置。

| 视口 | 回答与限制 | 主张定位 |
| --- | --- | --- |
| 1440 × 960 | [桌面回答](phase-10/answer-1440.png) | [桌面引文](phase-10/citation-1440.png) |
| 390 × 844 | [手机回答](phase-10/answer-390.png) | [手机引文](phase-10/citation-390.png) |

## 反例与修复

| 输入 / 原有现象 | 修复后实际结果 |
| --- | --- |
| 项目 A 点开文件，切 B 后才放行响应；B 显示 `当前来源：old…OLD PROJECT ONLY` | 项目切换与创建取消旧读取、后台刷新和工作区请求，回读校验文件 ID 与项目；空项目没有旧文件、旧关键词和计数。 |
| A 的 PDF 仍在解析，选中 B 也显示“正在解析…” | 上传进度与反馈绑定论文 ID，旧请求不能清除新请求的忙状态。成功、失败、切论文、切项目均有回归。目录只在主动操作时定位。 |
| 只有原文问答、没有方向综述，正文已有部分回答但侧栏 `blocked` | Paper Memory 侧栏同时读取原文问答和结构化记忆；部分回答显示 `partial`。缺失评分、版本、来源和匹配强度不做乐观推断。 |
| 计划文件来自其他项目，确认执行仍可用 | 计划、文件和任务匹配后才保存待执行计划；错配无法确认或恢复。草稿、取消、归属不明的文件不提供最终报告下载。 |
| API 访问预算报 `KeyError: 'budget_usage'`；预算 UI 无元素 | 公开响应、面板、研究轨迹和最终 Markdown 使用同一份持久化计数；旧记录无可用预算则显示“未记录执行预算”。无费用上限也保留正费用；12.34567 秒不再截为 12.3457。 |
| 两记录同一 DOI；旧产物缺佐证计数或有 any_of 命中但无就绪判定 | 两张决策页分别显示 2 条论文记录、1 项独立作品。另一个后端合成版本冲突样例为 3 条记录、1 项作品、1 组冲突。缺字段标“待核对”；作者使用资源不代表本项目有权限。 |
| 320px 论文检索栏右边界 336px；决策页长 DOI 撑宽；Tab 可进入收起的侧栏或离开抽屉 | 网格列允许缩小，决策内容可折行，宽表仅容器横滚。隐藏区不可交互，打开抽屉后键盘焦点留在其中，关闭后回到触发按钮。 |
| CLI 零分母显示 `null (0/0)` | Markdown 改为“无可评案例（分母为 0）”，机器可读 JSON 保持 null。项目没有独立 benchmark 看板，本阶段不创建看板。 |

## 滚动与键盘

实测滚动容器为 `.workflow-main`。在 1440 / 1024 / 390 / 320 px 真实问答中，按 Enter 跳转后展开“为什么命中这段证据”，`scrollTop` 分别为 **804→804、941→941、1705→1705、1804→1804**。宽度检查包含文档、滚动容器和内容区。工作台测试另覆盖长中英文标题、导出按钮和宽表独立滚动。

模拟接口回归中，Agent 轮询进入终态 **250→250**，方向精读资源回填 **700→700**，主动切换 Paper Table 后 **0**。四个宽度均检查 Tab、Shift+Tab 或 Esc 及焦点恢复。全量首次运行 78/79，因从手机切回桌面后侧栏自动展开，旧操作找不到“展开工作流侧栏”；恢复折叠状态后原测试和全量复跑通过。以上是 Chromium 上的指定场景，不是对全部浏览器、设备和滚轮驱动的保证。

## Agent 数据链

- 阶段 07/09 已持久化预算和执行计数，但没有向运行状态与执行响应公开。本阶段增加可空 `budget_usage`，同步 Python、OpenAPI 生成类型与手写契约；不更改调度、计费逻辑或数据库。旧数据兼容 `replans`；缺失、非法计数不套用当前环境默认值。CLI 启停命令不读取此响应。
- 首检、补检、增益、缺项和停止依据来自服务端。修订按 ID 关联到检索轮次；无法关联的记录保留服务端次序，不伪造具体时间。最终 Markdown 补充预算、修订和停止原因；不从中间文件拼接报告，不请求隐藏思考。
- 本机真实 worker 样例：`partial` 任务、`final` 文件，工具 6/8、模型调用 0/8、修订 0/2。按 run 与项目联查 SQLite 中的文件，核对 API 的状态、项目、文件 ID 和正文，界面重载前后均下载相同的 **12,218 字节**，执行请求仅 1 次。文件定稿不代表研究任务全部完成。运行时长及文件长度可随运行改变。
- Python 侧对修订、取消、回退、零命中、非法动作及恢复做独立回归，先核对报告实际用时，再归一化耗时做重放比较。浏览器故障/历史场景采用可控响应；并非每种异常都做了四层真实联调。

## 复现和边界

在仓库根目录执行[通用回归命令](repair-prompts/README.md#通用回归命令)，每轮用新临时目录和独立 SQLite。真实联调命令自动生成四张截图到 `SCHOLARFLOW_ACCEPTANCE_ROOT`。模拟测试默认 5173，可通过 `SCHOLARFLOW_E2E_PORT` 选空闲端口；不复用已有服务。

| 命令（环境与参数见上述链接） | 最终结果 |
| --- | --- |
| `.venv/bin/python -m unittest discover -s services/api/tests -p 'test_*.py'` | 576 通过，0 失败，0 跳过 |
| `npm run check`、`npm run build` | 均通过 |
| `npm run test:cli` | 3 通过，0 失败，0 跳过 |
| `npm run test:e2e` | 79 通过，0 失败，0 跳过；含离线、Demo、空项目、旧文件及迟到响应 |
| `npm --workspace @scholarflow/web exec -- playwright test --config=playwright.real.config.ts` | 3 通过，0 失败，0 跳过；真实后端、本地模拟外部源与合成 PDF |
| `npm run eval:rag -- --report-dir "$sf_run/rag"` | Markdown 与 JSON 已导出；构造题 135 条，真实开发集未执行 |

构造题中可答 105 条，Recall@5、MRR、引用精度、引用可定位率均为 1.0，矛盾逃逸率与全文误报率均为 0；拒答 30 条，拒答精度、召回均为 1.0。此处是分项指标，不等于真实问答准确率。

真实论文开发集：4 个启用候选、3 项独立作品，固定 PDF 缺失，校验 0/4、执行 0、评分未运行，距最低 50 条已验证样例仍差 50 条。需按[阶段 08](phase-08-evaluation.md)提供获准使用且可复核的固定 PDF 后重新校验和运行；无需专家审核。外部检索和真实模型调用均未执行，无线上效果结论。

代码入口：[问答](../apps/web/src/components/RagAnswerPanel.tsx)、[精读](../apps/web/src/views/PaperReaderPanel.tsx)、[工作台](../apps/web/src/views/WorkflowShell.tsx)、[项目请求](../apps/web/src/state/useWorkflowController.ts)、[Agent 轨迹](../apps/web/src/components/AgentSearchHistory.tsx)、[预算模型](../services/api/src/scholarflow_api/schemas.py)、[报告发布](../services/api/src/scholarflow_api/services/agent_report_service.py)、[研究缺口](../apps/web/src/views/GapBoardView.tsx)、[实验计划](../apps/web/src/views/ExperimentPlannerView.tsx)、[评测导出](../services/api/src/scholarflow_api/rag_benchmark.py)、[联调测试](../apps/web/e2e/real-backend.spec.ts)。
