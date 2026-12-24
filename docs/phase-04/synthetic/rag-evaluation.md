# ScholarFlow RAG Evaluation Report

- Report schema: `scholarflow_rag_evaluation.v4`
- Generated at: `2026-12-24T02:51:52.699303+00:00`

## constructed_fixture

Status: `complete`; cases: 135

> 固定 135-case 构造数据只用于回归检索、引用、拒答、矛盾和证据等级代码；其指标不得描述为真实论文、真实科研结论或专家标注准确率。

| Metric | Value | Denominator |
| --- | ---: | ---: |
| `recall_at_5` | 1.0 | 105 |
| `mrr` | 1.0 | 105 |
| `citation_precision` | 1.0 | 105 |
| `citation_locatability` | 1.0 | 105 |
| `contradiction_escape_rate` | 0.0 | 105 |
| `refusal_precision` | 1.0 | 30 |
| `refusal_recall` | 1.0 | 30 |
| `full_text_false_positive_rate` | 0.0 | 105 |
| `per_paper_diversity` | 1.0 | 105 |

## development_benchmark

Status: `partial`

这些指标来自经过固定来源、版本、页码、证据片段和机器锚点确定性校验的开发案例；用于衡量系统回归表现，不代表真实科研准确率。

部分候选未通过校验、输出无效或执行不完整。

评分过程 `scoring_status`: `complete`。完成评分不表示回答正确。

| Count | Cases |
| --- | ---: |
| `candidate_count` | 3 |
| `validated_count` | 2 |
| `attempted_count` | 2 |
| `executed_count` | 2 |
| `valid_answer_count` | 2 |
| `refusal_count` | 0 |
| `invalid_count` | 0 |
| `missing_count` | 0 |
| `blocked_count` | 0 |
| `failed_count` | 0 |

候选不含 disabled。已验证 = 缺失 + 受阻 + 失败 + 已执行；已执行 = 有效回答 + 拒答 + 无效输出。
有效回答指非空、可评估的回答，不代表其事实或引文正确。无适用分母时指标为 null。

- `validation_coverage`: 0.666667 (2/3)
- `execution_coverage`: 1.0 (2/2)

来源校验 `source_validation`: `partial`

- 来源 `wrong-label`: evidence_excerpt does not establish gold_claim wording, relation, conditions or value; evidence_excerpt does not support answer_expectation
- 评分 `second`: wrong_page: expected 1, got 2; wrong_section: expected results, got limitations; wrong_machine_anchor: chunk/excerpt hash is not approved; invalid_citation: claim has missing, unverified or mismatched evidence arxiv-2602.12345:limitations:p.2:chunk-2; unsupported_claim: statement fails the deterministic answer expectation; missing_or_ambiguous_measurement: value; answer_value_mismatch; answer_unit_mismatch

| Metric | Value | Denominator |
| --- | ---: | ---: |
| `recall_at_5` | 1.0 | 2 |
| `mrr` | 1.0 | 2 |
| `citation_precision` | 0.666667 | 3 |
| `citation_recall` | 1.0 | 2 |
| `citation_locatability` | 1.0 | 3 |
| `answer_format_valid` | 0.5 | 2 |
| `answer_value_correct` | 0.5 | 2 |
| `answer_unit_correct` | 0.5 | 2 |
| `required_conditions_correct` | 1.0 | 2 |
| `citation_binding_correct` | 0.5 | 2 |
| `final_answer_correct` | 0.5 | 2 |
| `answer_precision` | 0.5 | 2 |
| `answer_recall` | 0.5 | 2 |
| `refusal_precision` | null | 0 |
| `refusal_recall` | null | 0 |
| `contradiction_escape_rate` | null | 0 |
| `evidence_level_false_positive_rate` | 0.0 | 3 |
| `unsupported_claim_rate` | 0.333333 | 3 |
| `source_identity_accuracy` | 1.0 | 3 |
| `machine_anchor_accuracy` | 0.666667 | 3 |
| `page_locator_accuracy` | 0.666667 | 3 |
| `semantic_locator_accuracy` | null | 0 |
| `paragraph_locator_accuracy` | null | 0 |
| `table_locator_accuracy` | null | 0 |
| `figure_locator_accuracy` | null | 0 |

## expert_labelled_optional

Status: `not_configured`

专家审核是可选扩展，不是 development benchmark 的前置条件。

可选 expert dataset 未配置或为空；不影响开发评测。

## live_external_smoke

Status: `not_run`

离线 benchmark 不运行 arXiv/OpenAlex/PDF 网络检查；live smoke 必须由独立命令和独立报告执行。

Live external smoke 未使用 fixture 替代；网络失败应在独立报告中保持 partial/blocked。
