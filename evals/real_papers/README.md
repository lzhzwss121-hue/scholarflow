# ScholarFlow real-paper development evaluation

This directory is separate from the fixed 135-case constructed regression benchmark. Its default path is a deterministic, offline `development_benchmark`; human expert review is an optional extension.

## Current status

- `cases.development.json`: **4 generated candidates, validated 0/50**, covering 3 papers and 3 domains. They do not enter development metrics until fixed local PDFs pass source validation.
- `cases.expert.json`: optional expert dataset, currently empty. This does not block `npm run eval:rag`.
- `cases.unreviewed.json`: legacy compatibility input. New development work should use `cases.development.json` and `development_status`.
- Target: 50–100 validated development cases. The target is a coverage goal, not a reason to upgrade generated records.

The development metrics measure repeatable system behavior on fixed sources. They are not expert accuracy, human accuracy, inter-annotator agreement, scientific truth, or validation of paper conclusions.

## Files

| File | Role |
| --- | --- |
| `cases.schema.json` | Dataset v3 schema; v2 remains readable |
| `schema.json` | Compatibility reference retained for older tooling |
| `cases.development.json` | Default generated/validated development cases |
| `cases.unreviewed.json` | Legacy compatibility entry only |
| `cases.expert.json` | Optional expert-review dataset; currently empty |
| `resources.local.example.json` | Non-secret local PDF manifest template |
| `annotation-guide.md` | Optional advanced human review and adjudication procedure |
| `predictions.schema-fixture.json` | Evaluator contract fixture, never system evidence |

Local manifests matching `resources.local*.json` are ignored except for the example. Full PDFs, large excerpts and private reviewer identities must not be committed.

## Evaluation tiers and development states

| Tier | Purpose | Default behavior |
| --- | --- | --- |
| `constructed_fixture` | Deterministic retrieval/refusal code regression | Always runs; fixed at 135 cases |
| `development_benchmark` | Fixed-PDF, deterministically validated system regression | Default real-paper tier |
| `expert_labelled` | Optional human-reviewed extension | Empty means `not_configured`, never blocks development |
| `live_external_smoke` | Current external connectivity | Separate command/report only |

Development cases use these independent states:

- `generated`: candidate only; excluded from metrics.
- `validated`: passed current deterministic source and label checks; included.
- `maintainer_verified`: optional stronger development status; included, but not an expert claim.
- `invalid`: failed validation and retains explicit errors; excluded.
- `disabled`: intentionally excluded.

Expert `review_status` fields remain available for optional advanced review, but are not required for `development_benchmark`.

## Generate offline

Use a **new, explicitly authorized** manifest. The [example](resources.local.example.json) lists the three
expected source identities copied from the four repository candidates. Its hashes and page counts are
requirements, not observations of local PDFs. Save your own copy as `resources.local.json` here.
No network lookup, project-library discovery, upload, external judge or expert review is needed.

- Place only approved files under the example's relative `pdfs/` directory, or point each entry's
  `local_path` at its authorized file. A relative path is resolved against the manifest directory.
  Alternatively use `cache_root` plus a relative `cache_identifier` inside it. Do not commit these files.
- Give each edition its own stable `paper_id`, exact title, version, SHA-256, physical page count,
  public HTTP(S) URL without credentials/query/fragment and DOI, arXiv or OpenAlex identifier.
  Use `domain` for reporting (default `unspecified`); optional common `work_id` and `aliases` link editions.
  Do not put private metadata, paths or secrets in public identifiers. Correspondence to a publication is
  only as trustworthy as the supplied manifest; offline checks cannot authenticate a publisher.
- For a new corpus, replace the example entries. For the four existing cases, retain the exact identities,
  use `cases.development.json` as input below and skip generation. Matching files alone do **not** guarantee
  validation. Two existing candidates require structured table evidence, currently unsupported.

From the repository root, run this block twice with a new directory each time. Stop if generation fails.

```bash
sf_run=$(mktemp -d /private/tmp/sf-dev-eval.XXXXXX)
manifest_file=evals/real_papers/resources.local.json
cases_file="$sf_run/generated.json"
npm run eval:rag:dataset -- generate --resources "$manifest_file" --target 75 --output "$cases_file"
npm run eval:rag:dataset -- split-check --cases "$cases_file" --resources "$manifest_file"
npm run eval:rag:dataset -- validate --cases "$cases_file" --resources "$manifest_file" --output "$sf_run/validated.json"
env SCHOLARFLOW_DB_PATH="$sf_run/eval.sqlite3" SCHOLARFLOW_MODEL_PROVIDER=local \
  npm run eval:rag -- --real-dataset "$cases_file" --real-resources "$manifest_file" --report-dir "$sf_run/report"
```

Compare generated case IDs, questions, labels and splits, then validated case IDs, outcomes and
`report/real-paper-offline-system-predictions.json` (only created for eligible cases). Compare the
`development_benchmark` sections of `report/rag-evaluation.json`, not report timestamps.
Use fresh output paths under `/private/tmp`. Missing manifests block generation; a readable manifest with
zero eligible sources yields an empty dataset with per-resource status, not fallback questions.

The `paragraph.v1` rules use complete English or Chinese statements for explicit facts, measurements
with units and conditions, direct comparisons, limitations, failure examples and scoped non-reporting.
Narrow grammar excludes many natural paraphrases. Distractors only swap strict comparison subjects or
other observed values of the same metric and unit. The system's predictions never feed generation.
The `generation` record includes the manifest identity digest (not cache paths), rule version,
split seed, and exclusion counts. These count source sentences and discarded proposals, **not** scored cases.
The target (50–100, default 75) caps proposals after round-robin selection across sorted papers; it
does not fill shortfalls with synthetic cases. A changed corpus should be generated as a new benchmark.

Connected works are grouped by authority IDs, normalized titles, links, hashes and aliases. A bilingual
lexical screen links common equivalent question templates for split assignment without counting them as
the same work. It is not a general translation detector. The global 0.96 near-duplicate filter remains.
With three or more independent question/work groups, assignment targets 60/20/20 by group with at least
one per split; one group gets train only and two get train/dev. Check `split_coverage` for empty splits.

## Deterministic validation

Copy `resources.local.example.json` to ignored `resources.local.json` and fill the exact local PDF identity. Validation checks schema completeness, paper/version/source identity, SHA-256, page count and locator bounds, evidence excerpt presence and hash, the configured answer comparator, whole-document refusal probes, paper-level split isolation and duplicate/near-duplicate questions. Gold-only fields are projected out before ingestion, retrieval or RAG execution.

```bash
npm run eval:rag:dataset -- validate \
  --cases evals/real_papers/cases.development.json \
  --resources evals/real_papers/resources.local.json \
  --output /private/tmp/scholarflow-cases.validated.json

npm run eval:rag:dataset -- coverage \
  --cases evals/real_papers/cases.development.json

npm run eval:rag:dataset -- split-check \
  --cases evals/real_papers/cases.development.json
```

Schema correctness alone never upgrades a case. If a PDF is absent, version/hash differs, a page is missing, an excerpt cannot be found, or a refusal probe finds direct support, the candidate remains non-metric and the error is reported.

Generated cases start without a verified anchor. The validator reconstructs generated labels from
the pinned text, rechecks source wording, typed expectations, complete statements, page, section and
any supplied anchors. Only a unique supported positive claim earns a machine anchor. A refusal has
no positive citation or anchor: its locator is the scope of the non-reporting check. It requires an
explicit statement and checks all physical pages' extracted text, including material outside the
retrieval budget, for counterexamples. A missing phrase alone proves nothing. A page without a usable
text layer blocks validation; scans, structured tables, figures, equations, supplements and version
conflicts do not receive credit from prose matches. The text layer cannot establish visual absence.

`coverage` rechecks resources when passed `--resources`; without them it shows zero currently validated
development cases even for a saved success. `source_validation.by_outcome` separates missing sources,
ambiguous locations, bad labels, disabled cases and other failures. Compare `candidate_coverage`
(excluding disabled) with `validated_coverage`, each with independent work counts, language, domain,
case types and gaps per split. `groups.by_split` separates scores; the overall section pools all eligible
splits for regression, not a test-only estimate. `refusal_count` counts well-formed refusals;
`correct_refusal_count` requires an actually unanswerable question. Scores with no denominator are null.
The [phase 08 report](../../docs/phase-08-evaluation.md) separates synthetic execution from real coverage.

## Offline prediction and evaluation

The standard command can validate local resources, write a temporary validated dataset, run PDF parsing, chunk/FTS ingestion, retrieval and the real RAG answer service, then score only `offline_system_run` predictions:

```bash
SCHOLARFLOW_DB_PATH=/private/tmp/scholarflow-rag-eval.sqlite3 \
  npm run eval:rag -- \
  --real-dataset evals/real_papers/cases.development.json \
  --real-resources evals/real_papers/resources.local.json \
  --report-dir /private/tmp/scholarflow-rag-eval-report
```

Or run the two stages explicitly:

```bash
npm run eval:rag:real-predict -- \
  --cases /private/tmp/scholarflow-cases.validated.json \
  --resources evals/real_papers/resources.local.json \
  --output /private/tmp/scholarflow-real-predictions.json

SCHOLARFLOW_DB_PATH=/private/tmp/scholarflow-rag-eval-2.sqlite3 \
  npm run eval:rag -- \
  --real-dataset /private/tmp/scholarflow-cases.validated.json \
  --real-resources evals/real_papers/resources.local.json \
  --real-predictions /private/tmp/scholarflow-real-predictions.json
```

Without local resources, `development_benchmark` reports `blocked_missing_resources`. An empty optional expert file reports `not_configured`. Neither condition erases or blocks the completed constructed fixture section.

In v4 reports, inspect `source_validation` and `validation_coverage` before `execution_coverage`. Validated cases partition into missing, blocked, failed and executed; executed outputs partition into nonempty answers, refusals and invalid outputs. `scoring_status` tracks scoring, not answer quality. No executed outputs means no final-answer score. Check each metric's denominator: end-to-end retrieval recall counts all answerable opportunities, whereas final correctness counts observed outputs. Each prediction run uses a fresh workspace. See the [synthetic CLI example](../../docs/phase-04/synthetic/rag-evaluation.md).

## Coverage target

The 50–100 case goal should cover main-text facts, numerical values and units, tables, figures/captions, equations, experiment setup, datasets/metrics, conditional limitations, paper versions, supplemental material, `no_reliable_hit`, refusal and conflicting sources. Coverage output reports the actual count, for example `validated 18/50`; generated candidates are never counted as validated.

## Citation locator boundary

Runtime `machine_locator` binds paper, source hash/version, page, normalized section, chunk index/hash and evidence excerpt hash. `semantic_locator` is optional and may be emitted only when the parser actually identifies paragraph/table/figure/equation/abstract structure. Plain pypdf text containing “Table 2” remains a chunk and cannot claim structured table parsing.

Evaluation reports source identity, page, machine anchor and semantic locator separately. Runtime `citation_id` is not treated as a stable cross-version gold identifier. Semantic accuracy is `null` when the system made no semantic-locator attempt.

The verified chunk hash identifies the containing chunk; the excerpt hash identifies the actual normalized quote. Do not substitute one for the other. The runtime gets neither the expected quote nor the approved anchor from the evaluator.

## Deterministic answer expectations

New cases should define `answer_expectation` with one of `exact`, `normalized_text`, `numeric`, `numeric_with_unit`, `boolean`, `categorical`, `unordered_set`, `required_fact_slots`, or `refusal`. Numeric comparators preserve sign and magnitude; unit-aware comparison distinguishes percent from percentage points and reports value and unit independently. Required/forbidden terms and negation consistency are deterministic condition gates. A content match never bypasses citation binding when computing `final_answer_correct`.

Legacy `expected_answer`/`answer_comparator` records remain readable. A case with only `gold_claim` maps to `normalized_text`; this compatibility behavior is less expressive and may reject otherwise reasonable paraphrases, so it should not be used for new validated cases.

Bind each number to its own unit, metric and conditions before applying tolerance. A correct statement cannot mask an incorrect published statement. Check the displayed answer against published claims and their citations; withheld candidates are not published claims.

See [`annotation-guide.md`](annotation-guide.md) only if the optional expert-review workflow is needed.
