# 阶段 02 · P0｜论文精读按原文生成，消除跨领域模板误导

先读同目录 README.md 的通用约束，只执行本阶段。请在 ScholarFlow 实际修改并测试论文精读与摘要翻译。保留 12 节导航、已有来源定位、证据分级和本地无密钥工作模式。不要改写成固定领域的示范文案。

## 先复现

构造标题为“SharpSR for Image Super-Resolution”的合成 PDF，方法段包含“To reproduce our workflow, run convolution on the input. We introduce a novel loss function and prove a new theorem about reconstruction error. We evaluate PSNR and SSIM on Set5 and Set14.”，补足可解析的独立限制段。对照组只把 workflow 换成 approach。经上传和方向精读两个入口测试：当前第 6 节可能否认新损失和定理，并凭空加入多智能体记忆流程。两版均不得出现这些错误。可以写“作者声称提出损失函数和定理”，不能虚构公式、证明或断言定理成立。

## 实现与验收

1. 追踪 `services/workflow_runtime.py::persist_project_paper_card`、`direction_review.py::build_direction_readings` 到 `paper_card.py::generate_deep_paper_card`。检查 `infer_focus`、`build_math_section` 以及方法、实验、局限、反例和后续建议。关键词只用于查找候选，不能决定论文所属领域或贡献；去掉无证据的机制断言。数学解释仅根据提取到的公式、定义和上下文，信息不足标“未定位到可核验公式”，不等同于“论文没有公式”。
2. 复用 `signal_evidence`，将每条论文事实关联到本论文真实片段、章节、可用页码和证据等级。区分作者报告、已有工作、系统推断和建议实验。推断列出依据与待检验条件；缺字段保留未知，不用通用段落凑数。检查保存 Markdown、JSON、Paper Memory、Gap 输入，推断内容不得升级为论文事实。
3. 修复 `direction_review.py::translate_abstract_to_chinese` 把英文首句当中文翻译的问题。保留原摘要；中文原文、真实译文、英文原文、不可用分别标记。默认本地没有翻译能力时展示原文和明确提示。仅在用户显式开启并允许传输时，复用现有 provider 做受约束翻译或解释，输入限必要片段，要求结构化结果与引用；核对来源、数字、单位、条件和否定，失败回退原文，不能让模型决定证据等级。用模拟 provider 离线验证，无需付费调用。
4. 同步 schema、类型、`PaperReaderPanel.tsx` 和 `artifactHydration.ts`。沿用现有视觉，支持从解释查看原文；旧卡片无翻译来源时不得标为已译。长文、空章节、移动端和同页刷新保持可读、可导航。
5. 另测真实描述工具调度的合成 Agent 论文、仅摘要、用户粘贴文本、缺失公式、翻译失败和错误数值。运行 `test_full_text_evidence_contract.py`、`test_phase3_decision_memory_contract.py`、`paper_reader_quality.spec.ts` 及通用回归。交付两版超分论文第 6 节、引用与翻译降级结果，说明哪些功能离线可用。
