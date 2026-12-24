from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import ssl
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass
from typing import Any, Protocol

import certifi

from scholarflow_api.database import utc_now
from scholarflow_api.integrations.http import open_url


DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_OPENROUTER_EMBEDDING_MODEL = "qwen/qwen3-embedding-8b"
DEFAULT_LOCAL_DIMENSIONS = 384
DEFAULT_MIN_SCORE = 0.18
LOCAL_EMBEDDING_MODEL = "local/lexical-hash-v1"
DEFAULT_FTS_CANDIDATE_LIMIT = 80
_CJK_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_LATIN_PATTERN = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")
_RETRIEVAL_STOP_TERMS = {
    "about",
    "answer",
    "approach",
    "current",
    "evidence",
    "find",
    "from",
    "how",
    "method",
    "methods",
    "model",
    "models",
    "paper",
    "papers",
    "result",
    "results",
    "study",
    "that",
    "the",
    "these",
    "this",
    "use",
    "uses",
    "using",
    "what",
    "which",
    "with",
}
_CJK_QUERY_ALIASES: dict[str, tuple[str, ...]] = {
    "对象幻觉": ("object hallucination",),
    "物体幻觉": ("object hallucination",),
    "幻觉": ("hallucination",),
    "视觉定位": ("visual grounding",),
    "证据忠实性": ("evidence faithfulness",),
    "忠实性": ("faithfulness",),
    "检索增强生成": ("retrieval augmented generation", "rag"),
    "大语言模型": ("large language model", "llm"),
    "视觉语言模型": ("vision language model", "vlm"),
    "多模态大模型": ("multimodal large language model", "mllm"),
    "多模态": ("multimodal",),
    "机制可解释性": ("mechanistic interpretability",),
    "稀疏自编码器": ("sparse autoencoder", "sae"),
    "不确定性校准": ("uncertainty calibration",),
    "失败模式": ("failure mode",),
    "鲁棒性": ("robustness",),
    "解码": ("decoding",),
    "基准": ("benchmark",),
    "评测": ("evaluation",),
    "数据集": ("dataset",),
    "指标": ("metric",),
    "基线": ("baseline",),
    "实验": ("experiment",),
    "医学": ("medical",),
    "图像": ("image",),
    "分割": ("segmentation",),
}
# These aliases are query-time only. Keep the hash-v1 document representation
# and the old FTS index (whole runs + overlapping Chinese pairs) unchanged.
_CONCEPT_ALIASES: dict[str, tuple[str, ...]] = {}
for _chinese, _english in _CJK_QUERY_ALIASES.items():
    _key = _english[0]
    _CONCEPT_ALIASES[_key] = (*_CONCEPT_ALIASES.get(_key, _english), _chinese)
_CONCEPT_ALIASES.update({
    "object hallucination": (*_CONCEPT_ALIASES["object hallucination"], "object hallucinations", "目标幻觉"),
    "hallucination": (*_CONCEPT_ALIASES["hallucination"], "hallucinations", "hallucinated"),
    "evaluation": ("evaluation", "evaluating", "evaluate", "评估方法", "评测", "评估", "评价"),
    "image super resolution": ("image super resolution", "super resolution", "sisr", "图像超分辨率", "超分辨率", "图像超分"),
    "long document": ("long document", "long context", "long documents", "长文档", "长文本"),
    "retrieval question answering": ("retrieval question answering", "retrieval qa", "检索问答"),
    "question answering": ("question answering", "qa", "问答"),
    "retrieval": ("retrieval", "检索"),
    "refusal rate": ("refusal rate", "abstention rate", "拒答率"),
    "detect": ("detect", "detects", "detection", "detecting", "检测"),
    "medical image": ("medical image", "medical images", "医学图像", "医疗图像"),
    "causal mechanism": ("causal mechanism", "causal mechanisms", "因果机制"),
})
_ALIAS_TO_CONCEPT = {
    alias: concept
    for concept, aliases in _CONCEPT_ALIASES.items()
    for alias in aliases
}


def _term_pattern(term: str) -> str:
    if _CJK_PATTERN.fullmatch(term):
        return re.escape(term)
    return r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"


# Match the longest phrase first, so 对象幻觉 is not a second vote for 幻觉.
_CONCEPT_PATTERN = re.compile("|".join(
    _term_pattern(alias) for alias in sorted(_ALIAS_TO_CONCEPT, key=len, reverse=True)
))
_CONCEPT_MATCHERS = {
    concept: re.compile("|".join(map(_term_pattern, aliases)))
    for concept, aliases in _CONCEPT_ALIASES.items()
}
# Asking about the polarity of a finding does not require the article
# to contain the word "negative". Keep these in the original intent (and
# FTS probes) but don't count them as additional topics alongside a subject.
_QUERY_MODIFIERS = {
    "detect", "evaluation", "retrieval", "肯定", "否定", "肯定性", "否定性",
    "条件性", "肯定性陈述", "否定性陈述", "结果",
}
_QUERY_FILLERS = {
    "and", "or", "for", "can", "did", "does", "are", "please", "should", "could",
    "would", "how", "why", "under", "give", "show", "explain", "where", "when", "verify",
}
_CJK_FILLERS = re.compile(
    r"如何|怎样|请问|请给出|请说明|帮我|请|搜索|查找|需要|是否|哪些|什么|怎么|多少|"
    r"以及|或者|中的|上的|和|及|与|的|中|在|是|或|吗|了"
)
_PRIVATE_QUERY_TEXT = re.compile(
    r"(?:笔记|备注|private notes?|notes?)\s*[:：][^。；;]*|"
    r"(?:api[_ -]?key|password|token|secret|authorization|密钥|密码|令牌)\s*[:=：]\s*(?:bearer\s+)?[^\s,，;；]+|"
    r"(?:bearer\s+|sk-|github_pat_|gh[pousr]_)[\w.-]{4,}|"
    r"(?:https?://|(?:[a-z]:|~|\.{1,2}|(?<![a-z0-9]))[/\\])[^\s，。;；]+|"
    r"[\[<({](?:redacted|secret|private|placeholder|api[_ -]?key|token|已脱敏|敏感信息)[^>\]})]*[\]>)}]",
    re.I,
)
_EXCLUDED_TOPIC = re.compile(
    r"(?:排除|不包括|不考虑|不要检索|不包含|不涉及|不含|\b(?:exclude|excluding|except for)\s+)"
    r"([^，,、。.;；!！?？]+)", re.I,
)
_QUERY_CONTROL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("输出格式", re.compile(
        r"(?:请|只|仅)?(?:使用|用|以|按|返回|输出|写成|给出)?\s*(?:中文|英文|表格|列表|json|markdown)"
        r"(?:格式|形式)?(?:输出|返回|回答|展示|总结|列出)?|"
        r"\b(?:answer|respond|output|return)\s+(?:in |as )?(?:a )?(?:chinese|english|table|json|markdown)\b"
    )),
    ("只返回证据", re.compile(r"(?:请\s*)?(?:只|仅)\s*(?:返回|给出|提供)")),
    ("列表输出", re.compile(r"(?:请\s*)?(?:列出|罗列)")),
    ("按维度分别说明", re.compile(r"(?:分别说明|分别列出|逐项说明|逐项列出)")),
    ("必须可定位", re.compile(r"(?:可定位|可追溯|能够定位到原文的?)\s*(?:原文)?证据")),
    ("不要总结", re.compile(r"(?:请\s*)?不要\s*(?:总结|概括|扩写)")),
    ("限定当前上下文", re.compile(r"(?:基于以上|基于上述|(?:在)?当前项目中|回答以下问题)")),
)
_REQUESTED_FACET_PATTERNS: dict[str, tuple[str, ...]] = {
    "dataset": ("dataset", "benchmark", "数据集", "基准"),
    "metric": ("metric", "metrics", "score", "指标"),
    "failure_mode": ("failure mode", "failure case", "limitation", "失败模式", "失败案例", "局限"),
    "baseline": ("baseline", "baselines", "control group", "基线", "对照方法"),
    "method": ("method", "approach", "intervention", "方法", "干预"),
    "claim": ("claim", "finding", "conclusion", "主张", "结论"),
}
_CJK_ANCHOR_STOP_RUNS = {
    "以上",
    "以下",
    "请给出",
    "和页码",
    "分别",
    "说明",
    "返回",
    "列出",
    "给出",
    "证据",
    "问题",
    "回答",
    "文献",
    "论文",
}
_NON_DISTINCTIVE_ANCHORS = {
    "accuracy",
    "baseline",
    "baselines",
    "benchmark",
    "calibration",
    "comparison",
    "condition",
    "decrease",
    "direction",
    "does",
    "error",
    "expected",
    "failure mode",
    "increase",
    "limitation",
    "metric",
    "numeric",
    "original",
    "page",
    "report",
    "result",
    "score",
    "dataset",
}


class EmbeddingError(RuntimeError):
    pass


class EmbeddingProvider(Protocol):
    name: str
    model: str
    dimensions: int
    external_data_transfer: bool

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        ...

    def embed_query(self, text: str) -> list[float]:
        ...


@dataclass
class EmbeddingRun:
    provider: str
    model: str
    dimensions: int
    requested_chunks: int
    embedded_chunks: int
    skipped_chunks: int
    failed_chunks: int
    status: str
    external_data_transfer: bool
    warnings: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "dimensions": self.dimensions,
            "requested_chunks": self.requested_chunks,
            "embedded_chunks": self.embedded_chunks,
            "skipped_chunks": self.skipped_chunks,
            "failed_chunks": self.failed_chunks,
            "status": self.status,
            "external_data_transfer": self.external_data_transfer,
            "warnings": self.warnings,
        }


class LocalHashEmbeddingProvider:
    """Deterministic, dependency-free lexical embeddings for local-first retrieval.

    This is intentionally labelled as a hash embedding rather than a semantic
    model. It keeps a zero-key installation useful and provides a stable
    fallback, while OpenRouter can be selected explicitly for semantic vectors.
    """

    name = "local_lexical_hash"
    model = LOCAL_EMBEDDING_MODEL
    external_data_transfer = False

    def __init__(self, dimensions: int | None = None) -> None:
        configured = dimensions or _env_int(
            "SCHOLARFLOW_RAG_LOCAL_DIMENSIONS",
            DEFAULT_LOCAL_DIMENSIONS,
            minimum=64,
            maximum=2048,
        )
        self.dimensions = configured

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [local_hash_embedding(text, self.dimensions) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return local_hash_embedding(text, self.dimensions)


class OpenRouterEmbeddingProvider:
    name = "openrouter"
    external_data_transfer = True

    def __init__(self) -> None:
        self.model = os.getenv("OPENROUTER_RAG_MODEL") or DEFAULT_OPENROUTER_EMBEDDING_MODEL
        self.base_url = os.getenv("OPENROUTER_BASE_URL", DEFAULT_OPENROUTER_BASE_URL).rstrip("/")
        self.api_key = os.getenv("OPENROUTER_API_KEY") or ""
        self.app_url = os.getenv(
            "OPENROUTER_APP_URL",
            "https://github.com/lzhzwss121-hue/scholarflow",
        )
        self.app_title = os.getenv("OPENROUTER_APP_TITLE", "ScholarFlow")
        self.timeout_seconds = _env_float(
            "OPENROUTER_TIMEOUT_SECONDS",
            25.0,
            minimum=1.0,
            maximum=120.0,
        )
        self.batch_size = _env_int(
            "SCHOLARFLOW_RAG_EMBEDDING_BATCH_SIZE",
            16,
            minimum=1,
            maximum=64,
        )
        self.dimensions = 0

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            vectors.extend(self._embed(texts[start : start + self.batch_size], "search_document"))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        vectors = self._embed([text], "search_query")
        return vectors[0]

    def _embed(self, texts: list[str], input_type: str) -> list[list[float]]:
        if not self.api_key:
            raise EmbeddingError(
                "OPENROUTER_API_KEY 未配置；未向外部服务发送论文文本。"
            )
        if not texts:
            return []
        request = urllib.request.Request(
            f"{self.base_url}/embeddings",
            data=json.dumps(
                {
                    "model": self.model,
                    "input": texts,
                    "input_type": input_type,
                    "encoding_format": "float",
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": self.app_url,
                "X-Title": self.app_title,
            },
            method="POST",
        )
        try:
            with open_url(
                request,
                timeout=self.timeout_seconds,
                context=ssl.create_default_context(cafile=certifi.where()),
            ) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = _safe_http_error_detail(error)
            raise EmbeddingError(f"OpenRouter embedding 请求失败（HTTP {error.code}）：{detail}") from error
        except (urllib.error.URLError, TimeoutError, ssl.SSLError, json.JSONDecodeError) as error:
            raise EmbeddingError(
                f"OpenRouter embedding 请求失败（{error.__class__.__name__}）。"
            ) from error

        raw_rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(raw_rows, list) or len(raw_rows) != len(texts):
            raise EmbeddingError("OpenRouter embedding 返回数量与输入 chunk 数量不一致。")
        ordered = sorted(
            raw_rows,
            key=lambda row: int(row.get("index", 0)) if isinstance(row, dict) else 0,
        )
        vectors = [_validate_vector(row.get("embedding") if isinstance(row, dict) else None) for row in ordered]
        dimensions = len(vectors[0])
        if any(len(vector) != dimensions for vector in vectors):
            raise EmbeddingError("OpenRouter embedding 返回了不一致的向量维度。")
        self.dimensions = dimensions
        return vectors


def get_embedding_provider() -> EmbeddingProvider:
    selected = (os.getenv("SCHOLARFLOW_RAG_EMBEDDING_PROVIDER") or "local").strip().lower()
    if selected in {"local", "hash", "local-hash"}:
        return LocalHashEmbeddingProvider()
    if selected in {"openrouter", "open-router"}:
        return OpenRouterEmbeddingProvider()
    if selected in {"disabled", "none", "off"}:
        raise EmbeddingError("RAG embedding 已通过 SCHOLARFLOW_RAG_EMBEDDING_PROVIDER 禁用。")
    raise EmbeddingError(f"不支持的 RAG embedding provider：{selected}")


def embed_project_chunks(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    paper_id: str | None = None,
    force: bool = False,
    provider: EmbeddingProvider | None = None,
) -> EmbeddingRun:
    active_provider = provider or get_embedding_provider()
    parameters: list[Any] = [project_id]
    paper_filter = ""
    if paper_id:
        paper_filter = " AND paper_id = ?"
        parameters.append(paper_id)
    rows = [
        dict(row)
        for row in connection.execute(
            f"""
            SELECT id, chunk_hash, chunk_text, embedding_model,
                   embedding_dimensions, embedding_json
            FROM paper_chunks
            WHERE project_id = ?{paper_filter}
            ORDER BY paper_id ASC, chunk_index ASC
            """,
            parameters,
        ).fetchall()
    ]
    return _embed_chunk_rows(
        connection,
        rows=rows,
        force=force,
        provider=active_provider,
    )


def _embed_chunk_rows(
    connection: sqlite3.Connection,
    *,
    rows: list[dict[str, Any]],
    force: bool,
    provider: EmbeddingProvider,
) -> EmbeddingRun:
    active_provider = provider
    stored_dimensions = {
        int(row.get("embedding_dimensions") or 0)
        for row in rows
        if str(row.get("embedding_model") or "") == active_provider.model
        and str(row.get("embedding_json") or "")
        and int(row.get("embedding_dimensions") or 0) > 0
    }
    if not active_provider.dimensions and len(stored_dimensions) == 1:
        active_provider.dimensions = next(iter(stored_dimensions))
    mixed_stored_dimensions = len(stored_dimensions) > 1
    pending = [
        row
        for row in rows
        if force
        or mixed_stored_dimensions
        or not _row_has_compatible_embedding(row, active_provider)
    ]
    skipped = len(rows) - len(pending)
    if not pending:
        dimensions = _provider_dimensions(active_provider, rows)
        return EmbeddingRun(
            provider=active_provider.name,
            model=active_provider.model,
            dimensions=dimensions,
            requested_chunks=len(rows),
            embedded_chunks=0,
            skipped_chunks=skipped,
            failed_chunks=0,
            status="ready" if rows else "not_started",
            external_data_transfer=active_provider.external_data_transfer,
            warnings=[] if rows else ["当前范围没有可生成 embedding 的 chunk。"],
        )

    try:
        vectors = active_provider.embed_documents([str(row["chunk_text"]) for row in pending])
        if len(vectors) != len(pending):
            raise EmbeddingError("embedding provider 返回数量与待处理 chunk 数量不一致。")
        dimensions = len(vectors[0]) if vectors else 0
        if not dimensions or any(len(vector) != dimensions for vector in vectors):
            raise EmbeddingError("embedding provider 返回了空向量或不一致的向量维度。")
    except EmbeddingError as error:
        return EmbeddingRun(
            provider=active_provider.name,
            model=active_provider.model,
            dimensions=active_provider.dimensions,
            requested_chunks=len(rows),
            embedded_chunks=0,
            skipped_chunks=skipped,
            failed_chunks=len(pending),
            status="failed",
            external_data_transfer=active_provider.external_data_transfer,
            warnings=[str(error)],
        )

    now = utc_now()
    updated = 0
    for row, vector in zip(pending, vectors, strict=True):
        cursor = connection.execute(
            """
            UPDATE paper_chunks
            SET embedding_model = ?,
                embedding_dimensions = ?,
                embedding_json = ?,
                updated_at = ?
            WHERE id = ? AND chunk_hash = ?
            """,
            (
                active_provider.model,
                dimensions,
                json.dumps(vector, separators=(",", ":")),
                now,
                row["id"],
                row["chunk_hash"],
            ),
        )
        updated += max(0, int(cursor.rowcount or 0))
    failed = len(pending) - updated
    return EmbeddingRun(
        provider=active_provider.name,
        model=active_provider.model,
        dimensions=dimensions,
        requested_chunks=len(rows),
        embedded_chunks=updated,
        skipped_chunks=skipped,
        failed_chunks=failed,
        status="ready" if failed == 0 else "partial",
        external_data_transfer=active_provider.external_data_transfer,
        warnings=[] if failed == 0 else ["部分 chunk 在 embedding 期间已变化，未写入过期向量。"],
    )


def retrieve_project_chunks(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    query: str,
    top_k: int,
    paper_ids: list[str] | None = None,
    evidence_levels: list[str] | None = None,
    sections: list[str] | None = None,
    min_score: float = DEFAULT_MIN_SCORE,
    max_chunks_per_paper: int = 3,
    refresh_embeddings: bool = True,
    provider: EmbeddingProvider | None = None,
) -> dict[str, Any]:
    query_intent = split_query_intent(query)
    normalized_query = normalize_retrieval_text(query_intent["scientific_query"])
    query_anchors = retrieval_concept_terms(normalized_query)
    if not query_anchors:
        return _empty_retrieval_result(
            query,
            top_k,
            min_score,
            "检索问题没有保留可识别的科研主题；请补充方法、数据集、指标或失败模式。",
            query_anchor_terms=[],
            query_intent=query_intent,
        )
    effective_levels = list(evidence_levels or ["abstract_only", "full_text"])
    filters, parameters = _metadata_filters(
        project_id=project_id,
        paper_ids=paper_ids,
        evidence_levels=effective_levels,
        sections=sections,
    )
    candidate_chunks = int(
        connection.execute(
            f"""
            SELECT COUNT(*)
            FROM paper_chunks pc
            JOIN papers p ON p.id = pc.paper_id AND p.project_id = pc.project_id
            WHERE {' AND '.join(filters)}
            """,
            parameters,
        ).fetchone()[0]
    )
    candidate_limit = max(
        top_k * 12,
        _env_int(
            "SCHOLARFLOW_RAG_FTS_CANDIDATE_LIMIT",
            DEFAULT_FTS_CANDIDATE_LIMIT,
            minimum=20,
            maximum=500,
        ),
    )
    fts_query = build_fts5_query(normalized_query)
    rows = _fts_candidate_rows(
        connection,
        fts_query=fts_query,
        filters=filters,
        parameters=parameters,
        limit=candidate_limit,
    )
    fts_candidate_chunks = len(rows)
    if not rows and candidate_chunks == 0:
        return _empty_retrieval_result(
            query,
            top_k,
            min_score,
            "当前项目或筛选范围没有可检索的论文 chunk。",
            query_anchor_terms=query_anchors,
            query_intent=query_intent,
            candidate_chunks=candidate_chunks,
        )

    warnings: list[str] = []
    if not rows:
        rows = _bounded_semantic_candidate_rows(
            connection,
            filters=filters,
            parameters=parameters,
            limit=candidate_limit,
        )
        warnings.append(
            "SQLite FTS5/BM25 没有词法候选；仅在有界候选池中尝试可选 embedding，"
            "不会扫描并在 Python 中逐个计算全部 chunk 的词法分数。"
        )
    active_provider: EmbeddingProvider | None = provider
    embedding_run: EmbeddingRun | None = None
    try:
        active_provider = active_provider or get_embedding_provider()
        if refresh_embeddings:
            embedding_run = _embed_chunk_rows(
                connection,
                rows=rows,
                force=False,
                provider=active_provider,
            )
            warnings.extend(embedding_run.warnings)
            if embedding_run.embedded_chunks:
                rows = _refresh_embedding_columns(connection, rows)
        # Repeating a synonym or an instruction should not change the local
        # reranking score. No migration is needed for stored hash-v1 vectors.
        vector_query = " ".join(query_anchors) if active_provider.model == LOCAL_EMBEDDING_MODEL else normalized_query
        query_vector = active_provider.embed_query(vector_query)
        if active_provider.external_data_transfer:
            warnings.append(
                "已启用外部 semantic embedding：问题和候选原文 chunk 会发送给 "
                f"{active_provider.name}/{active_provider.model}。"
            )
    except EmbeddingError as error:
        query_vector = []
        warnings.append(str(error))

    scored: list[dict[str, Any]] = []
    vector_ready_count = 0
    title_anchor_frequency = Counter(
        anchor for candidate in rows
        for anchor in match_retrieval_concepts(query_anchors, str(candidate.get("paper_title") or ""))
    )
    positive_title_frequencies = [
        count for count in title_anchor_frequency.values() if count > 0
    ]
    minimum_title_frequency = min(positive_title_frequencies, default=0)
    title_identity_anchors = [
        anchor
        for anchor, count in title_anchor_frequency.items()
        if count == minimum_title_frequency and count > 0
    ]
    distinctive_anchors = set(query_anchors) - _NON_DISTINCTIVE_ANCHORS
    for row in rows:
        lexical_score = float(row.get("bm25_score") or 0.0)
        stored_vector = _parse_stored_vector(row, active_provider)
        vector_score = cosine_similarity(query_vector, stored_vector) if query_vector and stored_vector else 0.0
        searchable_text = " ".join(
            [
                str(row.get("paper_title") or ""),
                str(row.get("section") or ""),
                str(row.get("chunk_text") or ""),
            ]
        )
        # Title and section can help retrieve a candidate or disambiguate a
        # work, but only the cited excerpt can support a user-facing match.
        matched_query_terms = match_retrieval_concepts(query_anchors, str(row.get("chunk_text") or ""))
        excluded_terms = match_retrieval_concepts(query_intent["excluded_concepts"], searchable_text)
        distinctive_anchor_matched = (
            not distinctive_anchors
            or not distinctive_anchors.isdisjoint(matched_query_terms)
        )
        title_identity_matched = (
            not title_identity_anchors
            or bool(match_retrieval_concepts(title_identity_anchors, searchable_text))
        )
        anchor_coverage = len(matched_query_terms) / len(query_anchors)
        if stored_vector:
            vector_ready_count += 1
        if query_vector and stored_vector:
            if active_provider and (
                active_provider.model == LOCAL_EMBEDDING_MODEL
                or active_provider.name == "local_lexical_hash"
            ):
                hybrid_score = (
                    0.70 * lexical_score
                    + 0.25 * anchor_coverage
                    + 0.05 * max(0.0, vector_score)
                )
            else:
                hybrid_score = (
                    0.45 * lexical_score
                    + 0.20 * anchor_coverage
                    + 0.35 * max(0.0, vector_score)
                )
            retrieval_mode = "hybrid"
        else:
            hybrid_score = 0.72 * lexical_score + 0.28 * anchor_coverage
            retrieval_mode = "lexical_only"
        passes_relevance_gate = passes_query_relevance_gate(
            query_anchor_count=len(query_anchors),
            anchor_coverage=anchor_coverage,
            lexical_score=lexical_score,
            vector_score=max(0.0, vector_score),
            retrieval_mode=retrieval_mode,
            provider=active_provider,
        ) and distinctive_anchor_matched and title_identity_matched and not excluded_terms
        evidence_verified = bool(row.get("evidence_verified"))
        locatable = citation_is_locatable(row)
        passes_evidence_gate = (
            str(row.get("evidence_level") or "") != "full_text"
            or evidence_verified
        ) and locatable
        if (
            str(row.get("evidence_level")) == "full_text"
            and evidence_verified
            and hybrid_score > 0
        ):
            hybrid_score = min(1.0, hybrid_score + 0.015)
        scored.append(
            {
                **row,
                "lexical_score": round(lexical_score, 6),
                "vector_score": round(max(0.0, vector_score), 6),
                "hybrid_score": round(hybrid_score, 6),
                "anchor_coverage": round(anchor_coverage, 6),
                "matched_query_terms": matched_query_terms,
                "query_anchor_count": len(query_anchors),
                "passes_relevance_gate": passes_relevance_gate,
                "excluded_terms": excluded_terms,
                "passes_evidence_gate": passes_evidence_gate,
                "retrieval_mode": retrieval_mode,
                "stance": evidence_stance(normalized_query, str(row.get("chunk_text") or "")),
            }
        )

    scored.sort(
        key=lambda row: (
            float(row["hybrid_score"]),
            1
            if row.get("evidence_level") == "full_text"
            and bool(row.get("evidence_verified"))
            else 0,
            -int(row.get("chunk_index") or 0),
        ),
        reverse=True,
    )
    scored = merge_duplicate_versions(scored)
    selected: list[dict[str, Any]] = []
    per_work: Counter[str] = Counter()
    gated_count = 0
    excluded_count = 0
    below_score_count = 0
    evidence_gated_count = 0
    support_count = 0
    counterevidence_count = 0
    eligible_rows: list[dict[str, Any]] = []
    for row in scored:
        if float(row["hybrid_score"]) < min_score:
            below_score_count += 1
            continue
        if not bool(row["passes_relevance_gate"]):
            gated_count += 1
            if row["excluded_terms"]:
                excluded_count += 1
            continue
        if not bool(row["passes_evidence_gate"]):
            evidence_gated_count += 1
            continue
        eligible_rows.append(row)

    counter_rows = [
        row for row in eligible_rows if row.get("stance") == "counterevidence"
    ]
    other_rows = [
        row for row in eligible_rows if row.get("stance") != "counterevidence"
    ]
    selection_order = (
        [other_rows[0], counter_rows[0], *other_rows[1:], *counter_rows[1:]]
        if other_rows and counter_rows and top_k > 1
        else eligible_rows
    )
    for row in selection_order:
        work_id = str(row.get("canonical_work_id") or row["paper_id"])
        if per_work[work_id] >= max_chunks_per_paper:
            continue
        per_work[work_id] += 1
        if row.get("stance") == "counterevidence":
            counterevidence_count += 1
        else:
            support_count += 1
        selected.append(_retrieval_hit(row, rank=len(selected) + 1))
        if len(selected) >= top_k:
            break

    vector_complete = bool(query_vector) and vector_ready_count == len(rows)
    retrieval_mode = "hybrid" if query_vector and vector_ready_count else "lexical_only"
    if excluded_count:
        warnings.append(f"{excluded_count} 个候选包含明确排除的概念，未用于回答。")
    if not selected:
        status = "no_reliable_hit"
        if gated_count > excluded_count:
            warnings.append(
                "候选虽然达到数值阈值，但缺少足够 query anchor 原文重合，已拒绝向量碰撞或泛化词命中。"
            )
        if evidence_gated_count:
            warnings.append("没有符合定位及证据核验要求的候选。")
        if below_score_count:
            warnings.append(f"{below_score_count} 个候选未达到最小相关性阈值 {min_score:.2f}。")
    elif evidence_gated_count:
        status = "partial"
        warnings.append(
            "部分候选未通过 evidence gate：未验证 full_text 或缺少可定位页码/章节，"
            "未用于直接 citation。"
        )
    elif vector_complete and not warnings:
        status = "complete"
    else:
        status = "partial"
    provider_name = active_provider.name if active_provider else "disabled"
    model = active_provider.model if active_provider else ""
    dimensions = len(query_vector) if query_vector else 0
    score_explanation = retrieval_score_explanation(
        retrieval_mode=retrieval_mode,
        provider=active_provider,
    )
    covered = {term for hit in selected for term in hit["matched_query_terms"]}
    return {
        "query": query,
        "status": status,
        "retrieval_mode": retrieval_mode,
        "provider": provider_name,
        "embedding_model": model,
        "embedding_dimensions": dimensions,
        "external_data_transfer": bool(active_provider and active_provider.external_data_transfer),
        "candidate_chunks": candidate_chunks,
        "fts_candidate_chunks": fts_candidate_chunks,
        "vector_ready_chunks": vector_ready_count,
        "returned_hits": len(selected),
        "top_k": top_k,
        "min_score": min_score,
        "scientific_query": query_intent["scientific_query"],
        "answer_constraints": query_intent["answer_constraints"],
        "requested_facets": query_intent["requested_facets"],
        "query_anchor_terms": query_anchors,
        "fts_query": fts_query,
        "matched_concepts": [term for term in query_anchors if term in covered],
        "missing_concepts": [term for term in query_anchors if term not in covered],
        "rejected_by_min_score": below_score_count,
        "rejected_by_relevance_gate": gated_count,
        "rejected_by_evidence_gate": evidence_gated_count,
        "supporting_hits": support_count,
        "counterevidence_hits": counterevidence_count,
        "lexical_backend": "sqlite_fts5_bm25",
        "embedding_channel": (
            "semantic_external"
            if active_provider and active_provider.external_data_transfer
            else "lexical_hash"
            if active_provider
            and (
                active_provider.name == "local_lexical_hash"
                or active_provider.model == LOCAL_EMBEDDING_MODEL
            )
            else "disabled"
        ),
        "pipeline_stages": [
            "query_normalization",
            "bilingual_alias_expansion",
            "fts5_bm25",
            "optional_embedding",
            "metadata_filter",
            "reranking",
            "evidence_gate",
            "citation_construction",
        ],
        "score_explanation": score_explanation,
        "hits": selected,
        "warnings": list(dict.fromkeys(warnings)),
    }


def _metadata_filters(
    *,
    project_id: str,
    paper_ids: list[str] | None,
    evidence_levels: list[str],
    sections: list[str] | None,
) -> tuple[list[str], list[Any]]:
    parameters: list[Any] = [project_id]
    filters = ["pc.project_id = ?"]
    if paper_ids:
        placeholders = ",".join("?" for _ in paper_ids)
        filters.append(f"pc.paper_id IN ({placeholders})")
        parameters.extend(paper_ids)
    if evidence_levels:
        placeholders = ",".join("?" for _ in evidence_levels)
        filters.append(f"pc.evidence_level IN ({placeholders})")
        parameters.extend(evidence_levels)
    if sections:
        placeholders = ",".join("?" for _ in sections)
        filters.append(f"pc.section IN ({placeholders})")
        parameters.extend(sections)
    filters.append(
        "(pc.evidence_level <> 'full_text' OR pc.evidence_verified = 1)"
    )
    return filters, parameters


def build_fts5_query(query: str) -> str:
    terms = _query_concepts(split_query_intent(query)["scientific_query"])
    # A CJK word inside a full sentence is not an FTS token. Its ordered
    # overlapping pairs ARE contiguous tokens in the existing lexical_text.
    # Include the original spelling, a pair phrase, and word-level probes.
    # Only an exact concept can qualify a candidate after this broad lookup.
    primary: list[str] = []
    variants: list[str] = []
    probes: list[str] = []
    for concept in sorted(terms, key=lambda term: term in _QUERY_MODIFIERS):
        primary.append(concept)
        for alias in _CONCEPT_ALIASES.get(concept, (concept,)):
            if _CJK_PATTERN.fullmatch(alias) and len(alias) > 2:
                pairs = [alias[i:i+2] for i in range(len(alias) - 1)]
                primary.append(" ".join(pairs))
                probes.extend((pairs[0], pairs[-1]))
            if _CJK_PATTERN.fullmatch(alias) and len(alias) == 2:
                primary.append(alias)
            else:
                variants.append(alias)
    safe_terms: list[str] = []
    for term in dict.fromkeys(primary + variants + probes):
        normalized = normalize_retrieval_match_text(term)
        if not 2 <= len(normalized) <= 80:
            continue
        safe_terms.append('"' + normalized.replace('"', '""') + '"')
        if len(safe_terms) == 24:
            break
    return " OR ".join(safe_terms)


def _fts_candidate_rows(
    connection: sqlite3.Connection,
    *,
    fts_query: str,
    filters: list[str],
    parameters: list[Any],
    limit: int,
) -> list[dict[str, Any]]:
    if not fts_query:
        return []
    rows = [
        dict(row)
        for row in connection.execute(
            f"""
            SELECT
                pc.*,
                p.title AS paper_title,
                p.authors AS paper_authors,
                p.year AS paper_year,
                p.venue AS paper_venue,
                p.url AS paper_url,
                bm25(
                    paper_chunks_fts,
                    0.0, 0.0, 0.0, 3.0, 1.5, 1.0, 0.7
                ) AS bm25_rank
            FROM paper_chunks_fts
            JOIN paper_chunks pc ON pc.id = paper_chunks_fts.chunk_id
            JOIN papers p ON p.id = pc.paper_id AND p.project_id = pc.project_id
            WHERE paper_chunks_fts MATCH ?
              AND {' AND '.join(filters)}
            ORDER BY bm25_rank ASC, pc.updated_at DESC
            LIMIT ?
            """,
            [fts_query, *parameters, limit],
        ).fetchall()
    ]
    for index, row in enumerate(rows):
        row["bm25_score"] = round(1.0 / (1.0 + 0.12 * index), 6)
        row["candidate_source"] = "fts5_bm25"
    return rows


def _bounded_semantic_candidate_rows(
    connection: sqlite3.Connection,
    *,
    filters: list[str],
    parameters: list[Any],
    limit: int,
) -> list[dict[str, Any]]:
    rows = [
        dict(row)
        for row in connection.execute(
            f"""
            SELECT
                pc.*,
                p.title AS paper_title,
                p.authors AS paper_authors,
                p.year AS paper_year,
                p.venue AS paper_venue,
                p.url AS paper_url
            FROM paper_chunks pc
            JOIN papers p ON p.id = pc.paper_id AND p.project_id = pc.project_id
            WHERE {' AND '.join(filters)}
            ORDER BY
                CASE
                    WHEN pc.embedding_json <> '' THEN 0
                    ELSE 1
                END,
                pc.updated_at DESC
            LIMIT ?
            """,
            [*parameters, limit],
        ).fetchall()
    ]
    for row in rows:
        row["bm25_score"] = 0.0
        row["candidate_source"] = "bounded_embedding_pool"
    return rows


def citation_is_locatable(row: dict[str, Any]) -> bool:
    section = str(row.get("section") or "").strip().lower()
    level = str(row.get("evidence_level") or "")
    if not section or section == "unknown":
        return False
    if level == "full_text":
        return row.get("page_start") is not None
    return level == "abstract_only" and section == "abstract"


def evidence_stance(query: str, evidence_text: str) -> str:
    normalized_query = normalize_retrieval_text(query)
    if any(
        marker in normalized_query
        for marker in ("?", "what", "how", "whether", "是否", "什么", "如何", "请")
    ):
        return "context"
    query_negative = _contains_negation(normalized_query)
    evidence_negative = _contains_negation(evidence_text)
    if query_negative != evidence_negative:
        return "counterevidence"
    query_direction = _comparison_direction(normalized_query)
    evidence_direction = _comparison_direction(evidence_text)
    if query_direction and evidence_direction and query_direction != evidence_direction:
        return "counterevidence"
    return "support_candidate"


def _contains_negation(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:not|no|without|fail(?:s|ed)?|cannot|can't)\b|(?:不|未|没有|无法|并非)",
            normalize_retrieval_text(text),
        )
    )


def _comparison_direction(text: str) -> str:
    normalized = normalize_retrieval_text(text)
    if re.search(r"\b(?:increase|higher|improve|raise|gain)\w*\b|(?:提升|增加|高于|改善)", normalized):
        return "up"
    if re.search(r"\b(?:decrease|lower|reduce|degrade|drop)\w*\b|(?:下降|减少|低于|退化)", normalized):
        return "down"
    return ""


def merge_duplicate_versions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    works: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        work_id = str(row.get("canonical_work_id") or row.get("paper_id") or "")
        works.setdefault(work_id, []).append(row)

    selected: list[dict[str, Any]] = []
    for work_rows in works.values():
        by_paper: dict[str, list[dict[str, Any]]] = {}
        for row in work_rows:
            by_paper.setdefault(str(row.get("paper_id") or ""), []).append(row)
        preferred_paper_id = max(
            by_paper,
            key=lambda paper_id: (
                max(
                    (
                        1
                        if row.get("evidence_level") == "full_text"
                        and bool(row.get("evidence_verified"))
                        else 0
                    )
                    for row in by_paper[paper_id]
                ),
                len(by_paper[paper_id]),
                max(
                    float(row.get("hybrid_score") or 0.0)
                    for row in by_paper[paper_id]
                ),
            ),
        )
        duplicates = [
            paper_id
            for paper_id in by_paper
            if paper_id and paper_id != preferred_paper_id
        ]
        for row in by_paper[preferred_paper_id]:
            row["duplicate_paper_ids"] = duplicates
            selected.append(row)
    return sorted(
        selected,
        key=lambda row: float(row.get("hybrid_score") or 0.0),
        reverse=True,
    )


def local_hash_embedding(text: str, dimensions: int) -> list[float]:
    features = Counter(retrieval_terms(text, include_bigrams=True))
    vector = [0.0] * dimensions
    for feature, count in features.items():
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=16).digest()
        index = int.from_bytes(digest[:8], "big") % dimensions
        sign = 1.0 if digest[8] & 1 else -1.0
        vector[index] += sign * (1.0 + math.log(max(1, count)))
    return normalize_vector(vector)


def retrieval_terms(text: str, *, include_bigrams: bool = False) -> list[str]:
    normalized = expand_bilingual_retrieval_text(text)
    terms = _LATIN_PATTERN.findall(normalized)
    latin_words = list(terms)
    for term in latin_words:
        if "-" in term or "_" in term:
            terms.extend(part for part in re.split(r"[-_]+", term) if part)
    for run in _CJK_PATTERN.findall(normalized):
        characters = list(run)
        terms.extend(characters)
        terms.extend("".join(characters[index : index + 2]) for index in range(len(characters) - 1))
    if include_bigrams:
        terms.extend(
            f"{latin_words[index]}::{latin_words[index + 1]}"
            for index in range(len(latin_words) - 1)
        )
    return terms


def _query_concepts(scientific_query: str) -> list[str]:
    text = normalize_retrieval_match_text(scientific_query)
    terms: list[str] = []

    def add_literal(fragment: str) -> None:
        for token in re.findall(r"[a-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff]+", fragment):
            if _CJK_PATTERN.fullmatch(token):
                if token in _CJK_ANCHOR_STOP_RUNS:
                    continue
                terms.extend(word for word in _CJK_FILLERS.split(token)
                             if 2 <= len(word) <= 32 and word not in _CJK_ANCHOR_STOP_RUNS)
            elif (3 <= len(token) <= 80 and token not in _RETRIEVAL_STOP_TERMS
                  and token not in _QUERY_FILLERS and not token.isdigit()):
                terms.append(token)

    position = 0
    for match in _CONCEPT_PATTERN.finditer(text):
        add_literal(text[position:match.start()])
        terms.append(_ALIAS_TO_CONCEPT[match.group()])
        position = match.end()
    add_literal(text[position:])
    distinct = dict.fromkeys(terms)
    if "object hallucination" in distinct:
        distinct.pop("hallucination", None)
    return list(distinct)


def retrieval_concept_terms(text: str) -> list[str]:
    """One vote per scientific concept; modifiers are fallback topics."""
    terms = _query_concepts(split_query_intent(text)["scientific_query"])
    return [term for term in terms if term not in _QUERY_MODIFIERS] or terms


def match_retrieval_concepts(terms: list[str], text: str) -> list[str]:
    """Match the original text, never adjacent aliases appended by expansion."""
    document = normalize_retrieval_match_text(text)
    return [
        term for term in terms
        if (_CONCEPT_MATCHERS[term].search(document) if term in _CONCEPT_MATCHERS
            else re.search(_term_pattern(term), document))
    ]


def retrieval_anchor_terms(text: str) -> list[str]:
    """Surface anchors for answer verification, not independent coverage votes."""
    scientific_query = split_query_intent(text)["scientific_query"]
    anchors: list[str] = []
    for concept in _query_concepts(scientific_query):
        anchors.append(concept)
        anchors.extend(part for part in concept.split() if part not in _RETRIEVAL_STOP_TERMS)
        anchors.extend(alias for alias in _CONCEPT_ALIASES.get(concept, ())
                       if _CJK_PATTERN.fullmatch(alias) and alias in scientific_query)
    return list(dict.fromkeys(anchors))


def split_query_intent(question: str) -> dict[str, Any]:
    """Separate scientific retrieval content from answer-format instructions."""
    original = normalize_retrieval_text(question)
    scientific_query = _PRIVATE_QUERY_TEXT.sub(" ", original)
    answer_constraints: list[str] = []
    for label, pattern in _QUERY_CONTROL_PATTERNS:
        if pattern.search(scientific_query):
            answer_constraints.append(label)
            scientific_query = pattern.sub(" ", scientific_query)
    excluded = list(dict.fromkeys(
        term for phrase in _EXCLUDED_TOPIC.findall(scientific_query)
        for term in _query_concepts(phrase)
    ))
    scientific_query = _EXCLUDED_TOPIC.sub(" ", scientific_query)
    scientific_query = re.sub(
        r"^[\s,，、:：;；。.!！？?]*(?:请问|那么|因此|并且|以及|和|与)\s*",
        "",
        scientific_query,
        flags=re.IGNORECASE,
    )
    scientific_query = re.sub(r"[\s,，、:：;；。.!！？?]+", " ", scientific_query).strip()
    lower = scientific_query
    requested_facets = [
        facet
        for facet, markers in _REQUESTED_FACET_PATTERNS.items()
        if any(marker in lower for marker in markers)
    ]
    return {
        "scientific_query": scientific_query,
        "excluded_concepts": excluded,
        "answer_constraints": list(dict.fromkeys(answer_constraints)),
        "requested_facets": requested_facets,
    }


def matched_retrieval_anchors(anchors: list[str], document: str) -> list[str]:
    normalized_document = normalize_retrieval_match_text(
        expand_bilingual_retrieval_text(document)
    )
    matches: list[str] = []
    for anchor in anchors:
        normalized_anchor = normalize_retrieval_match_text(anchor)
        if not normalized_anchor:
            continue
        if _CJK_PATTERN.search(normalized_anchor):
            matched = normalized_anchor in normalized_document
        else:
            pattern = r"(?<![a-z0-9])" + r"[\s-]+".join(
                re.escape(part)
                for part in normalized_anchor.split()
                if part
            ) + r"(?![a-z0-9])"
            matched = bool(re.search(pattern, normalized_document))
        if matched:
            matches.append(anchor)
    return matches


def passes_query_relevance_gate(
    *,
    query_anchor_count: int,
    anchor_coverage: float,
    lexical_score: float,
    vector_score: float,
    retrieval_mode: str,
    provider: EmbeddingProvider | None,
) -> bool:
    if query_anchor_count <= 0:
        return lexical_score >= 0.18
    minimum_coverage = (
        1.0
        if query_anchor_count == 1
        else 0.50
        if query_anchor_count <= 6
        else 0.40
    )
    lexical_support = anchor_coverage >= minimum_coverage and lexical_score >= 0.18
    if lexical_support:
        return True
    semantic_provider = bool(
        retrieval_mode == "hybrid"
        and provider
        and provider.name != "local_lexical_hash"
        and provider.model != LOCAL_EMBEDDING_MODEL
    )
    return semantic_provider and vector_score >= 0.55


def lexical_relevance_score(
    query: str,
    query_terms: list[str],
    document: str,
    document_terms: set[str],
    document_frequency: Counter[str],
    document_count: int,
) -> float:
    anchor_terms = retrieval_anchor_terms(query)
    unique_query_terms = set(anchor_terms or query_terms)
    if not unique_query_terms:
        return 0.0
    weighted_total = 0.0
    weighted_match = 0.0
    for term in unique_query_terms:
        weight = math.log((document_count + 1) / (document_frequency.get(term, 0) + 1)) + 1.0
        weighted_total += weight
        if term in document_terms:
            weighted_match += weight
    coverage = weighted_match / weighted_total if weighted_total else 0.0
    phrase_bonus = (
        1.0
        if len(query) >= 4
        and normalize_retrieval_match_text(query) in normalize_retrieval_match_text(document)
        else 0.0
    )
    return min(1.0, 0.88 * coverage + 0.12 * phrase_bonus)


def cosine_similarity(left: list[float], right: list[float]) -> float:
    if not left or len(left) != len(right):
        return 0.0
    return max(-1.0, min(1.0, sum(a * b for a, b in zip(left, right, strict=True))))


def normalize_vector(vector: list[float]) -> list[float]:
    magnitude = math.sqrt(sum(value * value for value in vector))
    if not magnitude:
        return vector
    return [value / magnitude for value in vector]


def normalize_retrieval_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").lower()).strip()


def normalize_retrieval_match_text(value: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[-_]+", " ", str(value or "").lower())).strip()


def expand_bilingual_retrieval_text(value: Any) -> str:
    """Append deterministic Chinese/English equivalents for local retrieval.

    This is a small auditable concept lexicon, not machine translation. It
    improves both Chinese-query/English-paper and English-query/Chinese-paper
    recall without pretending the local hash provider is a semantic model.
    """

    normalized = normalize_retrieval_text(value)
    if not normalized:
        return ""
    equivalents: list[str] = []
    for chinese, english_aliases in sorted(
        _CJK_QUERY_ALIASES.items(),
        key=lambda item: len(item[0]),
        reverse=True,
    ):
        if chinese in normalized:
            equivalents.extend(english_aliases)
        for english in english_aliases:
            english_pattern = r"(?<![a-z0-9])" + r"[\s-]+".join(
                re.escape(part)
                for part in english.split()
                if part
            ) + r"(?![a-z0-9])"
            if re.search(english_pattern, normalize_retrieval_match_text(normalized)):
                equivalents.append(chinese)
    return " ".join([normalized, *dict.fromkeys(equivalents)]).strip()


def _retrieval_hit(row: dict[str, Any], *, rank: int) -> dict[str, Any]:
    page_start = row.get("page_start")
    page_end = row.get("page_end")
    page_label = (
        f"p.{page_start}"
        if page_start is not None and page_start == page_end
        else (
            f"pp.{page_start}-{page_end}"
            if page_start is not None and page_end is not None
            else "page-unknown"
        )
    )
    section = str(row.get("section") or "unknown")
    citation_id = f"{row['paper_id']}:{section}:{page_label}:chunk-{row['chunk_index']}"
    match_strength = retrieval_match_strength(
        hybrid_score=float(row["hybrid_score"]),
        anchor_coverage=float(row.get("anchor_coverage") or 0.0),
        matched_query_terms=list(row.get("matched_query_terms") or []),
        retrieval_mode=str(row.get("retrieval_mode") or "lexical_only"),
    )
    match_explanation = retrieval_match_explanation(
        row,
        match_strength=match_strength,
    )
    return {
        "rank": rank,
        "citation_id": citation_id,
        "project_id": str(row.get("project_id") or ""),
        "paper_id": str(row["paper_id"]),
        "paper_title": str(row.get("paper_title") or ""),
        "paper_authors": str(row.get("paper_authors") or ""),
        "paper_year": str(row.get("paper_year") or ""),
        "paper_venue": str(row.get("paper_venue") or ""),
        "paper_url": str(row.get("paper_url") or ""),
        "chunk_id": str(row["id"]),
        "chunk_index": int(row["chunk_index"]),
        "chunk_hash": str(row["chunk_hash"]),
        "doi": str(row.get("doi") or ""),
        "arxiv_id": str(row.get("arxiv_id") or ""),
        "openalex_id": str(row.get("openalex_id") or ""),
        "canonical_work_id": str(row.get("canonical_work_id") or row.get("paper_id") or ""),
        "duplicate_paper_ids": list(row.get("duplicate_paper_ids") or []),
        "source": str(row.get("source") or ""),
        "source_origin": str(row.get("source_origin") or ""),
        "evidence_level": str(row.get("evidence_level") or "metadata_only"),
        "evidence_verified": bool(row.get("evidence_verified")),
        "parser_version": str(row.get("parser_version") or "legacy.unknown"),
        "section": section,
        "page_start": page_start,
        "page_end": page_end,
        "text": str(row.get("chunk_text") or ""),
        "bm25_score": float(row.get("bm25_score") or 0.0),
        "lexical_score": float(row["lexical_score"]),
        "vector_score": float(row["vector_score"]),
        "hybrid_score": float(row["hybrid_score"]),
        "anchor_coverage": float(row.get("anchor_coverage") or 0.0),
        "matched_query_terms": list(row.get("matched_query_terms") or []),
        "stance": str(row.get("stance") or "context"),
        "candidate_source": str(row.get("candidate_source") or "fts5_bm25"),
        "match_strength": match_strength,
        "match_explanation": match_explanation,
    }


def retrieval_match_strength(
    *,
    hybrid_score: float,
    anchor_coverage: float,
    matched_query_terms: list[str],
    retrieval_mode: str,
) -> str:
    if matched_query_terms and anchor_coverage >= 0.6 and hybrid_score >= 0.35:
        return "strong"
    if (
        matched_query_terms
        and anchor_coverage >= 0.3
        and hybrid_score >= 0.22
    ) or (
        retrieval_mode == "hybrid"
        and hybrid_score >= 0.55
    ):
        return "moderate"
    return "borderline"


def retrieval_match_explanation(
    row: dict[str, Any],
    *,
    match_strength: str,
) -> str:
    matched = list(row.get("matched_query_terms") or [])
    anchor_count = max(0, int(row.get("query_anchor_count") or 0))
    matched_label = " / ".join(matched[:6]) if matched else "无直接词面锚点"
    evidence_label = (
        "已验证 PDF 全文"
        if str(row.get("evidence_level") or "") == "full_text"
        and bool(row.get("evidence_verified"))
        else "用户补充文本"
        if str(row.get("evidence_level") or "") == "supplemental_text"
        else "论文摘要"
        if str(row.get("evidence_level") or "") == "abstract_only"
        else "元数据"
    )
    strength_label = {
        "strong": "强命中",
        "moderate": "中等命中",
        "borderline": "门槛命中",
    }.get(match_strength, "门槛命中")
    return (
        f"{strength_label}：覆盖 {len(matched)}/{anchor_count} 个问题锚点"
        f"（{matched_label}）；关键词分 {float(row['lexical_score']):.2f}，"
        f"向量分 {float(row['vector_score']):.2f}，"
        f"混合分 {float(row['hybrid_score']):.2f}；证据来自{evidence_label}。"
    )


def retrieval_score_explanation(
    *,
    retrieval_mode: str,
    provider: EmbeddingProvider | None,
) -> str:
    if retrieval_mode == "lexical_only":
        return (
            "当前分数由 72% 关键词相关性与 28% 概念覆盖组成；结果仍须通过问题锚点覆盖门槛，"
            "该分数不是论文结论正确率。"
        )
    if provider and (
        provider.name == "local_lexical_hash"
        or provider.model == LOCAL_EMBEDDING_MODEL
    ):
        return (
            "本地模式先由 SQLite FTS5/BM25 召回，再以问题锚点覆盖和 5% lexical hash "
            "相似度重排；lexical hash 不是语义 embedding，结果仍须通过证据门槛。"
        )
    return (
        "外部语义模式的混合分由 45% 关键词相关性、20% 概念覆盖与 35% 向量相似度组成；"
        "语义命中仍不代表论文结论正确，必须核对 citation 原文。"
    )


def _refresh_embedding_columns(
    connection: sqlite3.Connection,
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_id = {
        str(row["id"]): dict(row)
        for row in connection.execute(
            """
            SELECT id, embedding_model, embedding_dimensions, embedding_json
            FROM paper_chunks
            WHERE id IN ({})
            """.format(",".join("?" for _ in rows)),
            [row["id"] for row in rows],
        ).fetchall()
    }
    for row in rows:
        refreshed = by_id.get(str(row["id"]))
        if refreshed:
            row.update(refreshed)
    return rows


def _row_has_compatible_embedding(
    row: dict[str, Any],
    provider: EmbeddingProvider,
) -> bool:
    if str(row.get("embedding_model") or "") != provider.model:
        return False
    vector = _parse_json_vector(row.get("embedding_json"))
    if not vector:
        return False
    expected_dimensions = provider.dimensions
    return not expected_dimensions or len(vector) == expected_dimensions


def _parse_stored_vector(
    row: dict[str, Any],
    provider: EmbeddingProvider | None,
) -> list[float]:
    if provider is None or str(row.get("embedding_model") or "") != provider.model:
        return []
    vector = _parse_json_vector(row.get("embedding_json"))
    if not vector:
        return []
    if provider.dimensions and len(vector) != provider.dimensions:
        return []
    return normalize_vector(vector)


def _parse_json_vector(value: Any) -> list[float]:
    try:
        parsed = json.loads(str(value or ""))
    except (json.JSONDecodeError, TypeError):
        return []
    try:
        return _validate_vector(parsed)
    except EmbeddingError:
        return []


def _validate_vector(value: Any) -> list[float]:
    if not isinstance(value, list) or not value:
        raise EmbeddingError("embedding provider 返回了空向量。")
    vector: list[float] = []
    for item in value:
        if not isinstance(item, (int, float)) or not math.isfinite(float(item)):
            raise EmbeddingError("embedding provider 返回了非法向量值。")
        vector.append(float(item))
    return vector


def _provider_dimensions(
    provider: EmbeddingProvider,
    rows: list[dict[str, Any]],
) -> int:
    if provider.dimensions:
        return provider.dimensions
    for row in rows:
        if str(row.get("embedding_model") or "") == provider.model:
            dimensions = int(row.get("embedding_dimensions") or 0)
            if dimensions:
                return dimensions
    return 0


def _empty_retrieval_result(
    query: str,
    top_k: int,
    min_score: float,
    warning: str,
    *,
    query_anchor_terms: list[str],
    query_intent: dict[str, Any] | None = None,
    candidate_chunks: int = 0,
) -> dict[str, Any]:
    query_intent = query_intent or split_query_intent(query)
    return {
        "query": query,
        "status": "no_reliable_hit",
        "retrieval_mode": "lexical_only",
        "provider": "",
        "embedding_model": "",
        "embedding_dimensions": 0,
        "external_data_transfer": False,
        "candidate_chunks": candidate_chunks,
        "fts_candidate_chunks": 0,
        "vector_ready_chunks": 0,
        "returned_hits": 0,
        "top_k": top_k,
        "min_score": min_score,
        "scientific_query": query_intent["scientific_query"],
        "answer_constraints": query_intent["answer_constraints"],
        "requested_facets": query_intent["requested_facets"],
        "query_anchor_terms": query_anchor_terms,
        "fts_query": build_fts5_query(query) if query_anchor_terms else "",
        "matched_concepts": [],
        "missing_concepts": query_anchor_terms,
        "rejected_by_min_score": 0,
        "rejected_by_relevance_gate": 0,
        "rejected_by_evidence_gate": 0,
        "supporting_hits": 0,
        "counterevidence_hits": 0,
        "lexical_backend": "sqlite_fts5_bm25",
        "embedding_channel": "disabled",
        "pipeline_stages": [
            "query_normalization",
            "bilingual_alias_expansion",
            "fts5_bm25",
            "optional_embedding",
            "metadata_filter",
            "reranking",
            "evidence_gate",
            "citation_construction",
        ],
        "score_explanation": (
            "当前没有可评分的命中；系统不会把空结果或低相关 chunk 包装成答案。"
        ),
        "hits": [],
        "warnings": [warning],
    }


def _safe_http_error_detail(error: urllib.error.HTTPError) -> str:
    try:
        payload = json.loads(error.read().decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return "远程服务拒绝请求"
    message = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(message, dict):
        message = message.get("message")
    normalized = re.sub(r"\s+", " ", str(message or "")).strip()
    return normalized[:240] or "远程服务拒绝请求"


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(maximum, value))


def _env_float(name: str, default: float, *, minimum: float, maximum: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(maximum, value))
