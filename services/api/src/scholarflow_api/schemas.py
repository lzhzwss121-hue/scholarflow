from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing_extensions import TypedDict


EvidenceLevel = Literal[
    "metadata_only",
    "abstract_only",
    "supplemental_text",
    "full_text",
]


class EvidenceQualification(BaseModel):
    level: EvidenceLevel = "metadata_only"
    verified: bool = False
    source_origin: str = ""
    character_count: int = Field(default=0, ge=0)
    page_count: int = Field(default=0, ge=0)
    section_names: list[str] = Field(default_factory=list)
    reason: str = "证据资格尚未建立。"

    @model_validator(mode="after")
    def full_text_requires_verification(self) -> "EvidenceQualification":
        if self.level == "full_text" and not self.verified:
            raise ValueError("full_text evidence must be verified")
        if self.verified and self.level != "full_text":
            raise ValueError("only full_text evidence may be verified")
        return self


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    description: str = ""
    keyword: str = ""
    field: str = ""
    language: str = "zh-CN"
    workflow: str = "survey-to-experiment"


class Project(BaseModel):
    id: str
    title: str
    description: str
    keyword: str
    field: str
    language: str
    workflow: str
    stage: str
    active_session_id: str | None
    created_at: str
    updated_at: str
    is_demo: bool = False


class Paper(BaseModel):
    id: str
    project_id: str
    title: str
    authors: str
    abstract: str
    year: str
    type: str
    venue: str
    source: str
    url: str
    pdf_url: str = ""
    doi: str = ""
    arxiv_id: str = ""
    openalex_id: str = ""
    canonical_work_id: str = ""
    relation: str
    priority: str
    code: str
    relevance_score: float
    relevance_quality: Literal["strong", "medium", "weak", "off_topic"] = "medium"
    matched_terms: list[str] = Field(default_factory=list)
    matched_terms_json: str = "[]"
    review_required: bool = False
    created_at: str

    @model_validator(mode="before")
    @classmethod
    def hydrate_matched_terms(cls, data):
        if isinstance(data, dict) and "matched_terms" not in data:
            try:
                parsed = json.loads(str(data.get("matched_terms_json") or "[]"))
            except json.JSONDecodeError:
                parsed = []
            data = dict(data)
            data["matched_terms"] = [str(item) for item in parsed] if isinstance(parsed, list) else []
        return data


class ArtifactCreate(BaseModel):
    project_id: str
    title: str = Field(min_length=1, max_length=200)
    kind: str = "markdown"
    content_markdown: str = ""
    content_json: str = ""
    diff: str = ""


class Artifact(BaseModel):
    id: str
    project_id: str
    title: str
    kind: str
    content_markdown: str
    content_json: str
    diff: str
    created_at: str
    updated_at: str


class ArtifactSummary(BaseModel):
    id: str
    project_id: str
    title: str
    kind: str
    created_at: str
    updated_at: str
    markdown_bytes: int
    json_bytes: int
    markdown_preview: str
    json_schema_version: str


class ArtifactSummaryPage(BaseModel):
    items: list[ArtifactSummary]
    total: int
    limit: int
    offset: int
    next_offset: int | None = None

    def __len__(self) -> int:
        return len(self.items)

    def __getitem__(self, index: int) -> ArtifactSummary:
        return self.items[index]


class ArtifactRef(BaseModel):
    id: str
    title: str
    kind: str
    created_at: str


class WorkflowStepState(BaseModel):
    step_id: str
    status: Literal["idle", "ready", "running", "partial", "complete", "blocked", "error"]
    label: str
    summary: str
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    artifact_refs: list[ArtifactRef] = Field(default_factory=list)
    updated_at: str


class LiteratureSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=300)
    max_results: int = Field(default=12, ge=1, le=30)
    sources: list[Literal["arxiv", "openalex"]] = Field(default_factory=lambda: ["arxiv", "openalex"])


class LiteratureSearchResponse(BaseModel):
    query: str
    expanded_queries: list[str]
    papers: list[Paper]
    artifact: Artifact
    errors: list[str]
    relevance_coverage: dict[str, int] = Field(default_factory=dict)
    workflow_steps: list[WorkflowStepState] = Field(default_factory=list)


class PaperCardCreateRequest(BaseModel):
    paper_id: str | None = None
    title: str = ""
    abstract: str = ""
    paper_text: str = Field(default="", max_length=50000)


class PaperCardSection(BaseModel):
    id: str
    title: str
    content: str
    kind: Literal["author_report", "prior_work", "inference", "proposal", "unknown"] = "unknown"
    evidence_fields: list[str] = Field(default_factory=list)


class AbstractPresentation(BaseModel):
    status: Literal["original_zh", "original_en", "original_other", "translated_zh", "unavailable"]
    original: str
    text: str
    note: str
    provider: str
    model: str
    source: str
    source_id: str
    external_data_sent: bool = False


class SignalEvidenceRef(BaseModel):
    paper_id: str = ""
    canonical_value: str = ""
    raw_value: str = ""
    source: str = ""
    section: str = ""
    page: int | None = None
    quote: str = ""
    confidence: str = ""
    validation_errors: list[str] = Field(default_factory=list)


class SignalEvidence(BaseModel):
    paper_id: str = ""
    field: str = ""
    canonical_value: str = ""
    raw_value: str = ""
    source: str = ""
    section: str = ""
    page: int | None = None
    quote: str = ""
    confidence: str = ""
    validation_errors: list[str] = Field(default_factory=list)
    evidence_refs: list[SignalEvidenceRef] = Field(default_factory=list)
    availability: Literal["verified", "partial", "missing", "invalid"] = "partial"

    @model_validator(mode="before")
    @classmethod
    def infer_legacy_availability(cls, value):
        if not isinstance(value, dict) or value.get("availability"):
            return value
        normalized = dict(value)
        if normalized.get("validation_errors"):
            normalized["availability"] = "invalid"
        elif normalized.get("source") == "pdf.full_text":
            normalized["availability"] = "verified"
        else:
            normalized["availability"] = "partial"
        return normalized


class PaperSignals(BaseModel):
    task: str = ""
    method: str = ""
    dataset: str = ""
    metric: str = ""
    baseline: str = ""
    claim: str = ""
    limitation: str = ""
    prior_work_limitation: str = ""
    contribution_type: str = ""
    contribution_evidence: str = ""
    missing_signals: list[str] = Field(default_factory=list)
    signal_evidence: dict[str, SignalEvidence] = Field(default_factory=dict)


class FullTextProvenance(BaseModel):
    status: Literal[
        "extracted",
        "supplemental_text",
        "not_available",
        "download_failed",
        "parse_failed",
        "disabled",
    ] = "not_available"
    pdf_url: str = ""
    source: str = ""
    page_count: int = 0
    character_count: int = 0
    error: str = ""
    failure_stage: str = ""
    recovery_hint: str = ""
    page_numbers: list[int] = Field(default_factory=list)
    section_names: list[str] = Field(default_factory=list)
    evidence_qualification: EvidenceQualification = Field(default_factory=EvidenceQualification)


class EvidenceSnippet(BaseModel):
    id: str = ""
    source: str = ""
    kind: str = ""
    text: str = ""
    note: str = ""
    confidence: str = ""
    section: str = ""
    page: int | None = None


class EvidencePack(BaseModel):
    evidence_level: str = ""
    confidence: str = ""
    source_confidence: str = ""
    extraction_confidence: str = ""
    snippets: list[EvidenceSnippet] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    grounding_summary: str = ""


class ResearchSightJudgment(BaseModel):
    field: str = ""
    evidence_snippet_id: str = ""
    confidence: str = ""
    rationale: str = ""


class BaselineVerification(BaseModel):
    evidence_level: str = "metadata_only"
    selection_basis: str = "metadata_candidate"
    citation_status: str = "not_checked"
    citation_note: str = ""
    code_status: str = "not_found"
    code_url: str = ""
    code_source: str = ""
    reproduction_status: str = "blocked"
    checks: dict[str, str] = Field(default_factory=dict)
    missing_evidence: list[str] = Field(default_factory=list)
    summary: str = ""


class BaselineReference(BaseModel):
    title: str
    year: str
    venue: str
    source: str
    url: str
    category: str
    method_family: str = ""
    reason: str
    strengths: str
    risks: str
    evidence_snippets: list[EvidenceSnippet] = Field(default_factory=list)
    confidence: str = ""
    evidence_gap: str = ""
    comparison_role: str = ""
    actionability_status: str = "blocked"
    next_action: str = ""
    experiment_anchor: dict[str, str] = Field(default_factory=dict)
    verification: BaselineVerification = Field(default_factory=BaselineVerification)


class BaselineMap(BaseModel):
    direction: str
    task_definition: str
    classic_baselines: list[BaselineReference]
    recent_strong_baselines: list[BaselineReference]
    alternative_paradigms: list[BaselineReference]
    common_benchmarks: list[str]
    evaluation_risks: list[str]
    open_questions: list[str]
    action_plan: list[str] = Field(default_factory=list)
    generated_from: list[str]
    evidence_summary: str = ""
    curator_notes: str


class ResearchSight(BaseModel):
    motivation_sharpness: str
    solution_elegance: str
    evaluation_integrity: str
    paradigm_inspiration: str
    why_good: str
    why_not_good: str
    better_angle: str
    baseline_comparison: str
    next_step_proposal: str
    evidence_pack: EvidencePack = Field(default_factory=EvidencePack)
    critique_evidence: list[ResearchSightJudgment] = Field(default_factory=list)


class PaperCard(BaseModel):
    abstract_presentation: AbstractPresentation | None = None
    id: str
    project_id: str
    paper_id: str | None
    paper_title: str = ""
    artifact_id: str | None
    source_artifact_title: str = ""
    card_source: Literal["paper_table", "direction_review_artifact", "manual_unbound"] = "paper_table"
    evidence_level: EvidenceLevel = "metadata_only"
    evidence_qualification: EvidenceQualification = Field(default_factory=EvidenceQualification)
    full_text: FullTextProvenance = Field(default_factory=FullTextProvenance)
    signals: PaperSignals = Field(default_factory=PaperSignals)
    sections: list[PaperCardSection]
    weakest_assumption: str
    minimal_reproduction: str
    created_at: str
    updated_at: str = ""


class PaperCardResponse(BaseModel):
    card: PaperCard
    artifact: Artifact


class PaperFullTextExtractResponse(BaseModel):
    paper_id: str
    text: str = ""
    evidence_level: EvidenceLevel = "metadata_only"
    evidence_quality: EvidenceLevel = "metadata_only"
    evidence_qualification: EvidenceQualification = Field(default_factory=EvidenceQualification)
    source: str = ""
    page_count: int = 0
    char_count: int = 0
    updated_at: str = ""
    full_text: FullTextProvenance = Field(default_factory=FullTextProvenance)
    card: PaperCard | None = None
    artifact: Artifact | None = None


class PaperChunk(BaseModel):
    id: str
    project_id: str
    paper_id: str
    chunk_index: int
    source: str
    source_origin: str = ""
    evidence_level: EvidenceLevel = "metadata_only"
    evidence_verified: bool = False
    doi: str = ""
    arxiv_id: str = ""
    openalex_id: str = ""
    title: str = ""
    section: str = "unknown"
    page_start: int | None = None
    page_end: int | None = None
    chunk_text: str
    char_count: int
    token_count: int
    chunk_hash: str
    index_version: str
    parser_version: str = "legacy.unknown"
    canonical_work_id: str = ""
    embedding_model: str = ""
    embedding_dimensions: int = 0
    created_at: str
    updated_at: str


class PaperChunkIndexRequest(BaseModel):
    paper_text: str = Field(default="", max_length=50000)


class PaperChunkIndexStatus(BaseModel):
    paper_id: str
    status: Literal["indexed", "not_indexed", "failed"]
    chunk_count: int = 0
    evidence_level: EvidenceLevel = "metadata_only"
    source: str = ""
    source_origin: str = ""
    sections: list[str] = Field(default_factory=list)
    page_numbers: list[int] = Field(default_factory=list)
    indexed_at: str = ""
    index_version: str = "paper_chunks.v1"
    embedding_status: Literal["not_started", "partial", "ready"] = "not_started"
    embedded_chunks: int = 0
    embedding_model: str = ""
    embedding_dimensions: int = 0
    message: str = ""


class ProjectRagIndexStatus(BaseModel):
    project_id: str
    total_papers: int = 0
    indexed_papers: int = 0
    total_chunks: int = 0
    full_text_chunks: int = 0
    abstract_chunks: int = 0
    unindexed_paper_ids: list[str] = Field(default_factory=list)
    latest_indexed_at: str = ""
    index_version: str = "paper_chunks.v1"
    embedding_status: Literal["not_started", "partial", "ready"] = "not_started"
    embedded_chunks: int = 0
    embedding_model: str = ""
    embedding_dimensions: int = 0


class RagEmbeddingRequest(BaseModel):
    force: bool = False


class RagEmbeddingStatus(BaseModel):
    scope: Literal["project", "paper"]
    project_id: str
    paper_id: str | None = None
    provider: str = ""
    model: str = ""
    dimensions: int = 0
    requested_chunks: int = 0
    embedded_chunks: int = 0
    skipped_chunks: int = 0
    failed_chunks: int = 0
    status: Literal["not_started", "ready", "partial", "failed"] = "not_started"
    external_data_transfer: bool = False
    warnings: list[str] = Field(default_factory=list)


class RagSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=6, ge=1, le=20)
    paper_ids: list[str] = Field(default_factory=list, max_length=100)
    evidence_levels: list[EvidenceLevel] = Field(
        default_factory=lambda: ["abstract_only", "full_text"],
        max_length=4,
    )
    sections: list[str] = Field(default_factory=list, max_length=30)
    min_score: float = Field(default=0.18, ge=0.0, le=1.0)
    max_chunks_per_paper: int = Field(default=3, ge=1, le=10)
    refresh_embeddings: bool = True


class RagSearchHit(BaseModel):
    rank: int
    citation_id: str
    project_id: str = ""
    paper_id: str
    paper_title: str
    paper_authors: str = ""
    paper_year: str = ""
    paper_venue: str = ""
    paper_url: str = ""
    chunk_id: str
    chunk_index: int
    chunk_hash: str
    doi: str = ""
    arxiv_id: str = ""
    openalex_id: str = ""
    canonical_work_id: str = ""
    duplicate_paper_ids: list[str] = Field(default_factory=list)
    source: str
    source_origin: str = ""
    evidence_level: EvidenceLevel
    evidence_verified: bool = False
    parser_version: str = "legacy.unknown"
    section: str
    page_start: int | None = None
    page_end: int | None = None
    text: str
    bm25_score: float = 0.0
    lexical_score: float
    vector_score: float
    hybrid_score: float
    anchor_coverage: float = 0.0
    matched_query_terms: list[str] = Field(default_factory=list)
    stance: Literal["support_candidate", "counterevidence", "context"] = "context"
    candidate_source: Literal["fts5_bm25", "bounded_embedding_pool"] = "fts5_bm25"
    match_strength: Literal["strong", "moderate", "borderline"] = "borderline"
    match_explanation: str = ""


class RagSearchResponse(BaseModel):
    query: str
    scientific_query: str = ""
    answer_constraints: list[str] = Field(default_factory=list)
    requested_facets: list[str] = Field(default_factory=list)
    status: Literal["complete", "partial", "no_reliable_hit", "failed"]
    retrieval_mode: Literal["hybrid", "lexical_only"]
    provider: str = ""
    embedding_model: str = ""
    embedding_dimensions: int = 0
    external_data_transfer: bool = False
    candidate_chunks: int = 0
    fts_candidate_chunks: int = 0
    vector_ready_chunks: int = 0
    returned_hits: int = 0
    top_k: int
    min_score: float
    query_anchor_terms: list[str] = Field(default_factory=list)
    matched_concepts: list[str] = Field(default_factory=list)
    missing_concepts: list[str] = Field(default_factory=list)
    fts_query: str = ""
    rejected_by_min_score: int = 0
    rejected_by_relevance_gate: int = 0
    rejected_by_evidence_gate: int = 0
    supporting_hits: int = 0
    counterevidence_hits: int = 0
    lexical_backend: str = "sqlite_fts5_bm25"
    embedding_channel: Literal[
        "lexical_hash",
        "semantic_external",
        "disabled",
    ] = "disabled"
    pipeline_stages: list[str] = Field(default_factory=list)
    score_explanation: str = ""
    hits: list[RagSearchHit] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class RagAnswerRequest(RagSearchRequest):
    language: Literal["zh-CN", "en"] = "zh-CN"


class RagClaimVerification(BaseModel):
    status: Literal["supported", "contradicted", "insufficient", "not_checked"]
    method: Literal[
        "exact_quote",
        "numeric_lexical",
        "rule_based",
        "model_checked",
        "human",
    ]
    reasons: list[str] = Field(default_factory=list)
    citation_ids: list[str] = Field(default_factory=list)
    provider: str = ""
    model: str = ""
    prompt_version: str = ""

    @model_validator(mode="after")
    def supported_status_requires_reliable_method(self) -> "RagClaimVerification":
        if self.status == "supported" and self.method not in {
            "exact_quote",
            "model_checked",
            "human",
        }:
            raise ValueError(
                "supported claims require exact_quote, model_checked, or human verification"
            )
        if self.method == "model_checked" and not all(
            (self.provider.strip(), self.model.strip(), self.prompt_version.strip())
        ):
            raise ValueError(
                "model_checked verification requires provider, model, and prompt_version"
            )
        return self


class RagQuoteSpan(BaseModel):
    """Half-open Unicode code point offsets into the identified citation's text."""

    citation_id: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def nonempty(self) -> "RagQuoteSpan":
        if self.end <= self.start:
            raise ValueError("An evidence range must contain at least one character.")
        return self


class RagAnswerClaim(BaseModel):
    id: str
    statement: str
    citation_ids: list[str] = Field(default_factory=list)
    confidence: Literal["low", "medium", "high"] = "low"
    evidence_level: EvidenceLevel = "metadata_only"
    verification: RagClaimVerification
    quote_spans: list[RagQuoteSpan] = Field(default_factory=list)


class RagCitationValidation(BaseModel):
    conflicting_claim_ids: list[str] = Field(default_factory=list)
    available_citation_ids: list[str] = Field(default_factory=list)
    used_citation_ids: list[str] = Field(default_factory=list)
    rejected_citation_ids: list[str] = Field(default_factory=list)
    rejected_claim_count: int = 0


class RagQualityCheck(BaseModel):
    id: str
    label: str
    status: Literal["pass", "warn", "fail", "not_applicable"]
    detail: str
    remediation: str = ""


class RagAnswerDimensions(BaseModel):
    traceability: float | None
    relevance: float | None
    faithfulness: float | None
    coverage: float | None
    correctness: Literal["unknown", "correct", "incorrect"]
    missing_aspects: list[str]
    conflict: bool


class RagQualityAssessment(BaseModel):
    evaluation_id: str
    quality_status: Literal[
        "strong_evidence",
        "review_required",
        "safe_refusal",
        "insufficient_evidence",
    ]
    score: float | None = None
    metrics: dict[str, float | int] = Field(default_factory=dict)
    dimensions: RagAnswerDimensions | None = None
    checks: list[RagQualityCheck] = Field(default_factory=list)
    strengths: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)
    human_review_required: bool = True
    disclaimer: str
    evaluated_at: str


class RagAnswerResponse(BaseModel):
    question: str
    status: Literal["complete", "partial", "no_reliable_hit", "failed"]
    answer_kind: Literal["grounded_synthesis", "extractive_evidence", "no_answer"]
    answer: str = ""
    claims: list[RagAnswerClaim] = Field(default_factory=list)
    unanswered_parts: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    retrieval: RagSearchResponse
    citations: list[RagSearchHit] = Field(default_factory=list)
    citation_validation: RagCitationValidation = Field(default_factory=RagCitationValidation)
    generation_provider: str = ""
    generation_model: str = ""
    external_data_transfer: bool = False
    quality_assessment: RagQualityAssessment | None = None
    artifact: Artifact | None = None
    warnings: list[str] = Field(default_factory=list)


class RagEvaluationRecord(BaseModel):
    id: str
    project_id: str
    answer_artifact_id: str | None = None
    question: str
    answer_status: Literal["complete", "partial", "no_reliable_hit", "failed"]
    answer_kind: Literal["grounded_synthesis", "extractive_evidence", "no_answer"]
    quality_status: Literal[
        "strong_evidence",
        "review_required",
        "safe_refusal",
        "insufficient_evidence",
    ]
    score: float | None = None
    generation_provider: str = ""
    generation_model: str = ""
    assessment: RagQualityAssessment
    created_at: str


class RagEvaluationListResponse(BaseModel):
    project_id: str
    total: int
    evaluations: list[RagEvaluationRecord] = Field(default_factory=list)


class DirectionReviewRequest(BaseModel):
    direction: str = Field(min_length=1, max_length=500)
    round: int = Field(default=1, ge=1, le=3)


class DirectionScope(BaseModel):
    direction: str
    round: int
    year_range: str
    included_scope: str
    excluded_scope: str
    subtopics: list[str]
    queries: list[str]


class DirectionPaperReading(BaseModel):
    abstract_presentation: AbstractPresentation | None = None
    paper: Paper
    abstract_translation: str
    evidence_level: EvidenceLevel = "metadata_only"
    evidence_qualification: EvidenceQualification = Field(default_factory=EvidenceQualification)
    full_text: FullTextProvenance = Field(default_factory=FullTextProvenance)
    signals: PaperSignals = Field(default_factory=PaperSignals)
    sections: list[PaperCardSection]
    research_sight: ResearchSight
    weakest_assumption: str
    minimal_reproduction: str
    counterexample: str
    follow_up_idea: str
    why_selected: str
    venue_signal: str
    self_read_priority: bool


class DirectionReviewResponse(BaseModel):
    direction: str
    memory_direction: str = ""
    search_trace: AgentSearchTrace | None = None
    round: int
    review_status: Literal["complete", "partial", "blocked"] = "complete"
    target_paper_count: int = 10
    round_read_count: int
    relevant_read_count: int = 0
    low_relevance_count: int = 0
    off_topic_count: int = 0
    relevance_coverage: dict[str, int] = Field(default_factory=dict)
    total_read_count: int
    recommended_paper_ids: list[str]
    direction_summary: str
    artifact_refs: list[ArtifactRef]
    errors: list[str]
    workflow_steps: list[WorkflowStepState] = Field(default_factory=list)


class WorkflowNoticeMessage(BaseModel):
    severity: Literal["info", "warning", "error"]
    code: str
    stage: str
    message: str
    occurred_at: str


class DirectionReviewRunStatusResponse(BaseModel):
    run_id: str
    project_id: str
    direction: str
    round: int
    status: Literal["queued", "running", "complete", "partial", "blocked", "failed", "cancelled"]
    stage: Literal["queued", "scoping", "retrieving", "reading", "curating", "persisting", "completed", "failed", "cancelled"]
    progress: int = Field(ge=0, le=100)
    message: str
    notices: list[WorkflowNoticeMessage] = Field(default_factory=list)
    result: DirectionReviewResponse | None = None
    queued_at: str = ""
    started_at: str = ""
    current_tool: str = ""
    last_heartbeat: str = ""
    created_at: str
    updated_at: str
    completed_at: str | None = None


class ExecutionConditions(BaseModel):
    """A project's current non-secret execution record, never paper defaults."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_max_length=160)

    anchor_paper_id: str = ""
    access_type: Literal["", "code", "api"] = ""
    access_status: Literal["", "verified", "unavailable", "unknown"] = ""
    access_evidence: str = Field(default="", max_length=300)
    provider: str = ""
    model_version: str = ""
    sample_size: str = ""
    seed: str = ""
    run_protocol: str = Field(default="", max_length=300)
    compute: str = ""
    resource_budget: str = ""
    annotation_protocol: str = Field(default="", max_length=300)
    success_threshold: str = ""
    stopping_threshold: str = ""

    @model_validator(mode="after")
    def non_secret_project_record(self) -> "ExecutionConditions":
        values = self.model_dump(exclude_defaults=True)
        if values and not self.anchor_paper_id:
            raise ValueError("请绑定当前项目中的论文记录。")
        for value in values.values():
            if re.search(
                r"[\x00-\x1f\x7f]|(?:api[ _-]?key|token|secret|password|authorization|"
                r"credential|密钥|密码|令牌)(?:\s*[:=]|\s+\S)|\bbearer\s+|"
                r"https?://[^/\s]*@|(?:sk-|gh[pousr]_|github_pat_|AKIA)[a-z0-9_-]{8,}|"
                r"-----BEGIN .*PRIVATE KEY|[A-Za-z0-9_+/=-]{40,}",
                value, re.IGNORECASE,
            ):
                raise ValueError("执行条件只允许单行非敏感信息，不得提交密钥或凭据。")
        return self


class ResearchDecisionRequest(BaseModel):
    goal: str = Field(default="", max_length=1000)
    execution_conditions: ExecutionConditions | None = None


class GapDecision(BaseModel):
    id: str
    title: str
    kind: Literal["true_gap", "engineering_gap", "pseudo_gap"]
    evidence: str
    weakness: str
    opportunity: str
    novelty_risk: Literal["low", "medium", "high"]
    feasibility: Literal["one-week", "one-month", "thesis-scale"]
    support_status: Literal["insufficient", "single_source", "corroborated", "conflicted"] = "insufficient"
    confidence: Literal["low", "medium", "high"] = "low"
    paper_ids: list[str] = Field(default_factory=list)
    evidence_refs: list[dict[str, str]] = Field(default_factory=list)
    validation_requirements: list[str] = Field(default_factory=list)
    gap_signature: dict[str, str] = Field(default_factory=dict)
    consistency_score: float = Field(default=0.0, ge=0.0, le=1.0)
    conflict_detected: bool = False
    independent_work_count: int = Field(default=0, ge=0)
    work_ids: list[str] = Field(default_factory=list)
    identity_warnings: list[str] = Field(default_factory=list)


class IdeaValidation(BaseModel):
    idea: str
    why_not_incremental: str
    difference_from_existing_work: str
    novelty_risk: Literal["low", "medium", "high"]
    feasibility: Literal["one-week", "one-month", "thesis-scale"]
    key_risks: list[str]


class DecisionIntent(BaseModel):
    raw_goal: str = ""
    focus: str = ""
    required_terms: list[str] = Field(default_factory=list)
    contrast_terms: list[str] = Field(default_factory=list)
    excluded_terms: list[str] = Field(default_factory=list)
    contribution_type: str = "unspecified"
    time_budget_days: int | None = None


class ExperimentPlan(BaseModel):
    status: Literal["ready", "partial", "blocked"] = "blocked"
    anchor_paper_id: str = ""
    anchor_paper_title: str = ""
    claim: str
    dataset: str
    baseline: str
    metrics: list[str]
    ablations: list[str]
    resources: str
    timeline: list[str]
    success_criterion: str
    failure_criterion: str
    unblock_suggestions: list[str] = Field(default_factory=list)
    goal_alignment: dict[str, object] = Field(default_factory=dict)
    readiness_checks: dict[str, str] = Field(default_factory=dict)
    execution_details: dict[str, dict[str, str]] = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list)


class ResearchDecisionResponse(BaseModel):
    gaps: list[GapDecision]
    validation: IdeaValidation
    experiment: ExperimentPlan
    artifacts: list[Artifact]
    decision_status: Literal["complete", "partial", "blocked"] = "complete"
    evidence_quality: dict[str, object] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    decision_intent: DecisionIntent | None = None
    workflow_steps: list[WorkflowStepState] = Field(default_factory=list)


class ResearchMemoryQueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    direction: str = Field(default="", max_length=500)
    top_k: int = Field(default=5, ge=3, le=8)


class PaperMemoryHit(BaseModel):
    paper: Paper
    direction: str
    round: int
    score: float
    title_score: float = 0.0
    keyword_score: float = 0.0
    section_score: float = 0.0
    priority_score: float = 0.0
    snippets: list[str]
    matched_query_terms: list[str] = Field(default_factory=list)
    query_coverage: float = 0.0
    evidence_quality: EvidenceLevel = "metadata_only"
    evidence_refs: list[dict[str, str]] = Field(default_factory=list)
    abstract_translation: str
    weakest_assumption: str
    minimal_reproduction: str
    counterexample: str
    follow_up_idea: str
    why_selected: str
    research_sight: ResearchSight
    self_read_priority: bool


class DirectionMemory(BaseModel):
    direction: str
    total_papers: int
    round_count: int
    summary: str
    paper_ids: list[str]
    baseline_map: BaselineMap | None = None
    updated_at: str


class ResearchMemoryClaim(BaseModel):
    id: str
    facet: str = ""
    statement: str
    support_status: Literal["corroborated", "single_source", "conflicted"]
    confidence: Literal["low", "medium", "high"]
    paper_ids: list[str]
    evidence_refs: list[dict[str, str]] = Field(default_factory=list)


class MemoryQueryCoverage(TypedDict, total=False):
    """All fields optional so pre-coverage artifacts can still be loaded."""

    memory_hit_count: int
    raw_chunk_count: int
    answer_status: Literal["complete", "partial", "blocked"]
    anchor_terms: list[str]
    matched_terms: list[str]
    missing_terms: list[str]
    scientific_query: str
    answer_constraints: list[str]
    requested_facets: list[str]
    covered_facets: list[str]
    missing_facets: list[str]
    facet_status: Literal["covered", "partial", "uncovered", "not_requested"]
    coverage: float
    minimum_coverage: float
    status: Literal["covered", "partial", "uncovered"]
    retrieval_backend: str


class ResearchMemoryQueryResponse(BaseModel):
    question: str
    top_k: int
    answer: str
    hits: list[PaperMemoryHit]
    direction_memory: DirectionMemory | None
    total_memories: int
    reliability_status: str = "reliable"
    reliability_reason: str = ""
    answer_summary: str = ""
    claims: list[ResearchMemoryClaim] = Field(default_factory=list)
    unanswered_parts: list[str] = Field(default_factory=list)
    query_coverage: MemoryQueryCoverage = Field(default_factory=dict)
    source_chunks: list[RagSearchHit] = Field(default_factory=list)
    artifact: Artifact
    warnings: list[str]
    workflow_steps: list[WorkflowStepState] = Field(default_factory=list)


class AgentPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    task: str = Field(min_length=1, max_length=1000)


class AgentExecuteRequest(BaseModel):
    confirmed: bool = True


AgentRunStatusLiteral = Literal[
    "planned",
    "running",
    "completed",
    "completed_with_warnings",
    "partial",
    "failed",
    "cancelled",
]

ToolEventStatusLiteral = Literal[
    "done",
    "running",
    "queued",
    "partial",
    "blocked",
    "failed",
    "cancelled",
]


class AgentSearchTrace(TypedDict):
    query: str
    queries: list[str]
    sources: list[str]
    failed_sources: list[str]
    fallback_reason: str
    status: Literal["ok", "partial", "empty", "failed", "blocked"]
    reason: str
    matched_concepts: list[str]
    missing_concepts: list[str]


class AgentStepMetrics(TypedDict, total=False):
    """Other metrics are tool-specific. Old observations have no search trace."""

    __pydantic_config__ = ConfigDict(extra="allow")
    search_trace: AgentSearchTrace


class AgentPlanStep(BaseModel):
    id: str
    title: str
    detail: str
    tool: str
    status: Literal["done", "running", "queued", "partial", "blocked", "failed", "cancelled"]
    metrics: AgentStepMetrics = Field(default_factory=dict)


class ModelCallAuditRecord(BaseModel):
    provider: str
    model: str
    purpose: str
    prompt_version: str
    request_timestamp: str
    latency_ms: int = 0
    response_status: str
    fallback_reason: str = ""
    requested_provider: str = ""
    requested_model: str = ""
    external_data_sent: bool = False
    estimated_cost_usd: float | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


AgentExecutionModeLiteral = Literal[
    "bounded_observe_reason_act",
    "deterministic_tool_graph",
]


class AgentRun(BaseModel):
    id: str
    project_id: str
    session_id: str
    task: str
    provider: str
    mode: str
    status: AgentRunStatusLiteral
    plan_json: str
    plan_artifact_id: str | None
    result_artifact_id: str | None
    created_at: str
    updated_at: str


class AgentPlanResponse(BaseModel):
    run_id: str
    project_id: str
    session_id: str
    task: str
    provider: str
    run_kind: Literal["research_workflow"] = "research_workflow"
    agent_label: Literal["Bounded Research Agent"] = "Bounded Research Agent"
    execution_mode: AgentExecutionModeLiteral = "bounded_observe_reason_act"
    model_call: ModelCallAuditRecord
    status: AgentRunStatusLiteral
    rationale: str
    steps: list[AgentPlanStep]
    artifact: Artifact


class AgentSearchAttempt(BaseModel):
    step_id: str
    kind: Literal["initial", "supplement", "retry"]
    query: str
    sources: list[str]
    max_results: int
    reason: str
    status: str
    covered: list[str]
    missing: list[str]
    conflicts: list[str]
    gained: list[str]
    work_count: int
    evidence_level: str
    revision_id: str
    stop_reason: str


class AgentRevisionSummary(BaseModel):
    revision_id: str
    trigger: str
    accepted: bool
    applied: bool
    executed: bool
    reasons: list[str]


class AgentBudgetUsage(BaseModel):
    """Public accounting only. Unknown legacy limits must not be filled from today's environment."""
    model_config = ConfigDict(strict=True, allow_inf_nan=False)

    steps_executed: int = Field(ge=0)
    max_steps: int = Field(gt=0)
    model_calls: int = Field(ge=0)
    max_model_calls: int = Field(gt=0)
    plan_revision_count: int = Field(ge=0)
    max_replans: int = Field(ge=0)
    runtime_seconds_used: float = Field(ge=0)
    max_runtime_seconds: int = Field(gt=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0)
    max_cost_usd: float | None = Field(default=None, gt=0)

    @classmethod
    def from_state(cls, state: dict) -> AgentBudgetUsage | None:
        limits = state.get("budgets")
        if not isinstance(limits, dict):
            return None
        revisions = [state[k] for k in ("replans", "plan_revision_count") if k in state]
        if not revisions or any(type(n) is not int or n < 0 for n in revisions):
            return None
        try:
            return cls.model_validate({
                **{key: limits.get(key) for key in cls.model_fields if key.startswith("max_")},
                "steps_executed": state.get("steps_executed"),
                "model_calls": state.get("model_calls"),
                "plan_revision_count": max(revisions),
                "runtime_seconds_used": state.get("runtime_seconds_used"),
                "estimated_cost_usd": state.get("estimated_cost_usd"),
            })
        except ValueError:
            return None


class AgentReportBinding(BaseModel):
    budget_usage: AgentBudgetUsage | None = None
    action_mode: Literal["model", "local", "fallback", "unknown"] = "unknown"
    search_history: list[AgentSearchAttempt] = Field(default_factory=list)
    plan_revisions: list[AgentRevisionSummary] = Field(default_factory=list)
    stop_reason: str = ""
    project_id: str = ""
    plan_artifact_id: str | None = None
    result_artifact_id: str | None = None
    report_status: Literal["final", "draft", "missing", "unknown"] = "unknown"


class AgentExecuteResponse(AgentReportBinding):
    run_id: str
    run_kind: Literal["research_workflow"] = "research_workflow"
    agent_label: Literal["Bounded Research Agent"] = "Bounded Research Agent"
    execution_mode: AgentExecutionModeLiteral = "bounded_observe_reason_act"
    model_call: ModelCallAuditRecord | None = None
    status: AgentRunStatusLiteral
    artifact: Artifact | None = None
    papers: list[dict[str, object]] = Field(default_factory=list)
    paper_count: int = 0
    summary_metrics: dict[str, object] = Field(default_factory=dict)
    run_status_summary: str = ""
    warnings: list[str] = Field(default_factory=list)
    artifact_refs: list[ArtifactRef] = Field(default_factory=list)
    workflow_steps: list[WorkflowStepState] = Field(default_factory=list)
    steps: list[AgentPlanStep]
    queued_at: str = ""
    started_at: str = ""
    completed_at: str | None = None
    current_tool: str = ""
    last_heartbeat: str = ""
    updated_at: str = ""


class AgentRunStatusResponse(AgentReportBinding):
    run_id: str
    run_kind: Literal["research_workflow"] = "research_workflow"
    agent_label: Literal["Bounded Research Agent"] = "Bounded Research Agent"
    execution_mode: AgentExecutionModeLiteral = "bounded_observe_reason_act"
    model_call: ModelCallAuditRecord | None = None
    status: AgentRunStatusLiteral
    steps: list[AgentPlanStep]
    summary_metrics: dict[str, object] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    artifact_refs: list[ArtifactRef] = Field(default_factory=list)
    workflow_steps: list[WorkflowStepState] = Field(default_factory=list)
    run_status_summary: str = ""
    current_tool: str = ""
    papers: list[dict[str, object]] = Field(default_factory=list)
    paper_count: int = 0
    artifact: Artifact | None = None
    queued_at: str = ""
    started_at: str = ""
    completed_at: str | None = None
    last_heartbeat: str = ""
    updated_at: str


class Session(BaseModel):
    id: str
    project_id: str
    title: str
    status: str
    created_at: str
    updated_at: str


class ToolEvent(BaseModel):
    id: str
    session_id: str
    time_label: str
    tool: str
    status: ToolEventStatusLiteral
    summary: str
    created_at: str
