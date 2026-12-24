from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from scholarflow_api.abstract_translation import build_abstract_presentation, render_abstract_markdown
from scholarflow_api.full_text import qualify_card_context
from scholarflow_api.rag_context import evidence_sentences
from scholarflow_api.schemas import EvidenceQualification


@dataclass
class PaperCardSection:
    id: str
    title: str
    content: str
    kind: str = "unknown"
    evidence_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SignalEvidenceRef:
    canonical_value: str
    raw_value: str
    source: str
    section: str
    page: int | None
    quote: str
    confidence: str
    validation_errors: list[str] = field(default_factory=list)
    paper_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SignalEvidence:
    field: str
    canonical_value: str
    raw_value: str
    source: str
    section: str
    page: int | None
    quote: str
    confidence: str
    validation_errors: list[str] = field(default_factory=list)
    evidence_refs: list[SignalEvidenceRef] = field(default_factory=list)
    availability: str = "partial"
    paper_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PaperSignals:
    task: str
    method: str
    dataset: str
    metric: str
    baseline: str
    claim: str
    limitation: str
    prior_work_limitation: str
    contribution_type: str
    contribution_evidence: str
    missing_signals: list[str]
    signal_evidence: dict[str, SignalEvidence] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DeepPaperCard:
    paper_title: str
    evidence_level: str
    evidence_qualification: EvidenceQualification
    signals: PaperSignals
    sections: list[PaperCardSection]
    weakest_assumption: str
    minimal_reproduction: str
    counterexample: str
    follow_up_idea: str
    abstract_presentation: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "paper_title": self.paper_title,
            "abstract_presentation": self.abstract_presentation,
            "evidence_level": self.evidence_level,
            "evidence_qualification": self.evidence_qualification.model_dump(),
            "signals": self.signals.to_dict(),
            "sections": [section.to_dict() for section in self.sections],
            "weakest_assumption": self.weakest_assumption,
            "minimal_reproduction": self.minimal_reproduction,
            "counterexample": self.counterexample,
            "follow_up_idea": self.follow_up_idea,
        }


SECTION_TITLES = [
    ("research_problem", "1. 研究问题与背景"),
    ("prior_work", "2. 已有研究与不足"),
    ("author_reasoning", "3. 作者可能的思考路径重建"),
    ("intuition", "4. 核心 Intuition"),
    ("method_pipeline", "5. 方法 Pipeline 与真实例子"),
    ("math_theory", "6. 数学与理论解释"),
    ("experiment_logic", "7. 实验逻辑与 Claim 验证"),
    ("takeaways", "8. Take-aways"),
    ("weakest_assumption", "9. 最脆弱的假设"),
    ("minimal_reproduction", "10. 一周最小复现实验"),
    ("counterexample", "11. 反例设计"),
    ("follow_up", "12. 非增量 Follow-up Idea"),
]


def generate_deep_paper_card(
    paper: dict[str, Any],
    extra_context: str = "",
    *,
    evidence_qualification: EvidenceQualification | None = None,
    abstract_presentation: dict[str, Any] | None = None,
) -> DeepPaperCard:
    title = normalize_space(paper.get("title") or "Untitled Paper")
    abstract = normalize_space(paper.get("abstract") or "")
    venue = normalize_space(paper.get("venue") or paper.get("source") or "unknown venue")
    qualification = qualify_card_context(
        extra_context,
        evidence_qualification,
        has_abstract=bool(abstract),
    )
    evidence_level = qualification.level
    signals = extract_paper_signals(
        title=title,
        abstract=abstract,
        paper_text=extra_context,
        paper_text_source=(
            "pdf.full_text"
            if qualification.level == "full_text" and qualification.verified
            else "user.supplemental_text"
        ),
        venue=venue,
    )
    for evidence in signals.signal_evidence.values():
        evidence.paper_id = str(paper.get("id") or "")
        for ref in evidence.evidence_refs:
            ref.paper_id = evidence.paper_id
    sections = compose_sections(signals, evidence_level, title)
    by_id = {s.id: s.content for s in sections}
    if abstract_presentation is None:
        abstract_presentation = build_abstract_presentation(paper, allow_remote=False)
    return DeepPaperCard(
        paper_title=title,
        evidence_level=evidence_level,
        evidence_qualification=qualification,
        signals=signals,
        sections=sections,
        weakest_assumption=by_id["weakest_assumption"],
        minimal_reproduction=by_id["minimal_reproduction"],
        counterexample=by_id["counterexample"],
        follow_up_idea=by_id["follow_up"],
        abstract_presentation=abstract_presentation,
    )


INSUFFICIENT_PREFIX = "当前证据不足"

DATASET_NAMES = [
    "MMBench",
    "MMMU",
    "MME",
    "MM-Vet",
    "POPE",
    "CHAIR",
    "CHAIRs",
    "MMHal-Bench",
    "AMBER",
    "HallusionBench",
    "LLaVA-Bench",
    "LLaVA-Wild",
    "SEED-Bench",
    "RealWorldQA",
    "ScienceQA",
    "MathVista",
    "ChartQA",
    "DocVQA",
    "TextVQA",
    "VizWiz",
    "VQA v2",
    "OK-VQA",
    "A-OKVQA",
    "GQA",
    "RefCOCO",
    "COCO",
    "ImageNet",
    "Set5",
    "Set14",
    "BSD100",
    "Urban100",
    "Manga109",
    "DIV2K",
    "EndoVis-18",
    "OfficeBench",
]

METRIC_ALIASES = {
    "accuracy": ["accuracy", "acc"],
    "F1": ["F1", "F1-score", "F1 score"],
    "precision": ["precision"],
    "recall": ["recall"],
    "AUC": ["AUC"],
    "mAP": ["mAP"],
    "IoU": ["IoU"],
    "win rate": ["win rate"],
    "human evaluation": ["human evaluation"],
    "PSNR": ["PSNR"],
    "SSIM": ["SSIM"],
    "LPIPS": ["LPIPS"],
    "FID": ["FID"],
    "BLEU": ["BLEU"],
    "ROUGE": ["ROUGE"],
    "CIDEr": ["CIDEr"],
    "faithfulness": ["faithfulness"],
    "grounding accuracy": ["grounding accuracy"],
    "hallucination rate": ["hallucination rate"],
    "CHAIRs": ["CHAIRs", "CHAIR-s"],
    "CHAIRi": ["CHAIRi", "CHAIR-i"],
    "Dice": ["Dice", "Dice score", "Dice coefficient"],
    "task success rate": ["task success rate", "success rate", "task completion rate"],
    "step failure rate": ["step failure rate", "failed steps rate", "failure rate of agent steps"],
    "execution steps": ["execution steps", "number of execution steps"],
}

DATASET_ALIASES = {name: [name] for name in DATASET_NAMES}
DATASET_ALIASES.pop("CHAIRs", None)
DATASET_ALIASES["CHAIR"] = ["CHAIR", "CHAIRs"]
DATASET_ALIASES["MMHal-Bench"] = ["MMHal-Bench", "MMHalBench"]
DATASET_ALIASES["LLaVA-Bench"] = ["LLaVA-Bench", "LLaV A-Bench"]

BASELINE_ALIASES = {
    "LLaVA-1.5": ["LLaVA-1.5", "LLaVA 1.5", "LLaV A-1.5", "LLaV A 1.5"],
    "LLaVA": ["LLaVA", "LLaV A"],
    "InstructBLIP": ["InstructBLIP", "Instruct-BLIP"],
    "BLIP-2": ["BLIP-2", "BLIP2"],
    "MiniGPT-4": ["MiniGPT-4", "MiniGPT4"],
    "GPT-4V": ["GPT-4V", "GPT4V"],
    "GPT-4o": ["GPT-4o", "GPT4o"],
    "Qwen2.5-VL": ["Qwen2.5-VL", "Qwen2.5 VL"],
    "Qwen2-VL": ["Qwen2-VL", "Qwen2 VL"],
    "Qwen-VL": ["Qwen-VL", "Qwen VL"],
    "mPLUG-Owl": ["mPLUG-Owl"],
    "CLIPScore": ["CLIPScore", "CLIP Score"],
    "VCD": ["VCD"],
    "ICD": ["ICD"],
    "OPERA": ["OPERA"],
    "DoLa": ["DoLa"],
    "No memory": ["No memory", "No-memory", "memory-less", "memoryless"],
    "Synapse": ["Synapse"],
    "AWM": ["AWM", "A WM"],
}

OWN_LIMITATION_MARKERS = [
    "a limitation of our",
    "our limitation",
    "our method is limited",
    "our approach is limited",
    "our model is limited",
    "we are limited",
    "we cannot",
    "we do not",
    "failure case",
    "future work",
]

PRIOR_WORK_MARKERS = [
    "existing methods",
    "existing models",
    "prior work",
    "previous work",
    "previous methods",
    "current methods",
    "these models",
    "these methods",
]


@dataclass
class EvidenceSegment:
    source: str
    section: str
    page: int | None
    text: str


def evidence_boundary_sentence(evidence_level: str) -> str:
    if evidence_level == "metadata_only":
        return (
            "证据边界（metadata_only）：当前没有 abstract/PDF/正文，下面是基于标题和元数据的阅读提纲，"
            "不是完整正文阅读结论。"
        )
    if evidence_level == "supplemental_text":
        return (
            "证据边界（supplemental_text）：当前包含用户补充文本，但未通过 PDF 来源、页码和解析验证，"
            "可辅助阅读，不能作为全文级结论。"
        )
    return (
        "证据边界（abstract_only）：当前没有 PDF/完整正文，下面是基于标题和摘要的阅读提纲，"
        "不能当作已讲清整篇论文。"
    )


def extract_paper_signals(
    title: str,
    abstract: str,
    paper_text: str = "",
    venue: str = "",
    *,
    paper_text_source: str = "pdf.full_text",
) -> PaperSignals:
    title_text = normalize_space(title)
    abstract_text = normalize_space(abstract)
    segments = build_evidence_segments(
        title_text,
        abstract_text,
        paper_text,
        paper_text_source=paper_text_source,
    )
    contribution_type, contribution_ref = extract_contribution(segments)
    contribution_evidence = f"贡献证据：{contribution_ref.quote}" if contribution_ref else ""
    task, task_evidence = extract_task_signal_from_segments(segments, title_text)
    method, method_evidence = extract_method_signal_from_segments(segments, contribution_type)
    dataset, dataset_evidence = extract_named_signal_from_segments(
        segments,
        DATASET_ALIASES,
        "dataset",
        "未发现明确 dataset/benchmark 名称",
        context_markers=["dataset", "benchmark", "evaluation", "evaluate", "experiment", "train", "test", "using", " on "],
    )
    metric, metric_evidence = extract_named_signal_from_segments(
        segments,
        METRIC_ALIASES,
        "metric",
        "未发现明确 metric/evaluation 指标",
        context_markers=["metric", "measure", "report", "evaluation", "evaluate", "score", "accuracy", "rate"],
    )
    baseline, baseline_evidence = extract_baseline_signal_from_segments(segments)
    claim, claim_evidence = extract_claim_signal_from_segments(segments, title)
    limitation, limitation_evidence = extract_own_limitation_signal(segments)
    prior_work_limitation, prior_work_evidence = extract_prior_work_limitation_signal(segments)
    signal_evidence = {
        field_name: evidence
        for field_name, evidence in [
            ("task", task_evidence),
            ("method", method_evidence),
            ("dataset", dataset_evidence),
            ("metric", metric_evidence),
            ("baseline", baseline_evidence),
            ("claim", claim_evidence),
            ("limitation", limitation_evidence),
            ("prior_work_limitation", prior_work_evidence),
            ("contribution", contribution_ref),
        ]
        if evidence is not None
    }
    signal_evidence.update(extract_context_signals(segments))
    signals = PaperSignals(
        task=task,
        method=method,
        dataset=dataset,
        metric=metric,
        baseline=baseline,
        claim=claim,
        limitation=limitation,
        prior_work_limitation=prior_work_limitation,
        contribution_type=contribution_type,
        contribution_evidence=contribution_evidence,
        missing_signals=[],
        signal_evidence=signal_evidence,
    )
    signals.missing_signals = [
        field
        for field in ["method", "dataset", "metric", "baseline", "claim", "limitation"]
        if not has_signal(getattr(signals, field))
    ]
    return signals


def build_evidence_segments(
    title: str,
    abstract: str,
    paper_text: str,
    *,
    paper_text_source: str = "pdf.full_text",
) -> list[EvidenceSegment]:
    segments: list[EvidenceSegment] = []
    if title:
        segments.append(EvidenceSegment(source="metadata.title", section="title", page=None, text=title))
    if abstract:
        segments.append(EvidenceSegment(source="metadata.abstract", section="abstract", page=None, text=abstract))
    raw = str(paper_text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return segments
    if "[PDF page " not in raw and "[Section: " not in raw:
        current_section = "unknown"
        buffer: list[str] = []
        found_heading = False
        for line in raw.splitlines():
            heading = classify_plain_section_heading(line)
            if heading:
                found_heading = True
                if buffer:
                    segments.append(
                        EvidenceSegment(
                            source=paper_text_source,
                            section=current_section,
                            page=None,
                            text=normalize_space(" ".join(buffer)),
                        ),
                    )
                    buffer = []
                if heading == "references":
                    break
                current_section = heading
                continue
            if line.strip():
                buffer.append(line.strip())
        if buffer:
            segments.append(
                EvidenceSegment(
                    source=paper_text_source,
                    section=current_section if found_heading else "unknown",
                    page=None,
                    text=normalize_space(" ".join(buffer)),
                ),
            )
        return segments

    page: int | None = None
    section = "unknown"
    buffer: list[str] = []

    def flush() -> None:
        text = normalize_space(" ".join(buffer))
        if text:
            segments.append(
                EvidenceSegment(
                    source=paper_text_source,
                    section=section,
                    page=page,
                    text=text,
                ),
            )
        buffer.clear()

    for line in raw.splitlines():
        page_match = re.fullmatch(r"\[PDF page (\d+)\]", line.strip())
        if page_match:
            flush()
            page = int(page_match.group(1)) if paper_text_source == "pdf.full_text" else None
            continue
        section_match = re.fullmatch(r"\[Section: ([a-z_]+)\]", line.strip())
        if section_match:
            flush()
            section = section_match.group(1)
            continue
        if line.strip():
            buffer.append(line.strip())
    flush()
    return segments


def classify_plain_section_heading(line: str) -> str:
    normalized = normalize_space(line).strip(" .:-").lower()
    normalized = re.sub(r"^\d+(?:\.\d+)*[\s.:-]*", "", normalized)
    headings = {
        "abstract": "abstract",
        "introduction": "introduction",
        "related work": "related_work",
        "background": "related_work",
        "method": "method",
        "methods": "method",
        "methodology": "method",
        "approach": "method",
        "experiments": "experiments",
        "experimental setup": "experiments",
        "evaluation": "experiments",
        "results": "results",
        "analysis": "results",
        "limitations": "limitations",
        "failure cases": "limitations",
        "discussion": "limitations",
        "conclusion": "conclusion",
        "references": "references",
        "bibliography": "references",
    }
    return headings.get(normalized, "")


def extract_method_signal_from_segments(
    segments: list[EvidenceSegment],
    contribution_type: str,
) -> tuple[str, SignalEvidence | None]:
    hit = find_ranked_own_sentence(
        segments,
        purpose="method",
        allowed_sections={"abstract", "method", "experiments", "unknown"},
    )
    if hit:
        segment, sentence = hit
        value = f"方法证据：{sentence}"
        return value, make_signal_evidence("method", value, sentence, segment)
    if contribution_type == "benchmark":
        hit = find_ranked_own_sentence(
            segments,
            purpose="benchmark",
            allowed_sections={"abstract", "method", "experiments", "unknown"},
        )
        if hit:
            segment, sentence = hit
            value = f"评测/benchmark 构造方法：{sentence}"
            return value, make_signal_evidence("method", value, sentence, segment)
    return "", None


def extract_named_signal_from_segments(
    segments: list[EvidenceSegment],
    aliases: dict[str, list[str]],
    field_name: str,
    missing_reason: str,
    *,
    context_markers: list[str],
) -> tuple[str, SignalEvidence | None]:
    matches_by_key: dict[str, tuple[int, int, SignalEvidenceRef]] = {}
    match_order = 0
    for segment in segments:
        if segment.source == "metadata.title" or segment.section in {"references", "related_work", "front_matter"}:
            continue
        for sentence in split_sentences(segment.text):
            if is_prior_work_sentence(sentence) or excludes_evaluation(sentence):
                continue
            lower = f" {sentence.lower()} "
            sentence_matches: list[tuple[str, str]] = []
            for canonical, variants in aliases.items():
                for variant in variants:
                    pattern = r"(?<![A-Za-z0-9])" + re.escape(variant) + r"(?![A-Za-z0-9])"
                    match = re.search(pattern, sentence, flags=re.IGNORECASE)
                    if match:
                        if (
                            field_name == "dataset"
                            and canonical == "CHAIR"
                            and re.search(r"\b(?:metrics?|scores?)\b", lower)
                            and not re.search(r"\b(?:dataset|benchmark|evaluate(?:d|s)?\s+on)\b", lower)
                        ):
                            continue
                        sentence_matches.append((canonical, match.group(0)))
                        break
            if not sentence_matches:
                if field_name != "dataset":
                    continue
            if not any(marker.lower() in lower for marker in context_markers):
                continue
            dynamic_matches = extract_dynamic_dataset_names(sentence) if field_name == "dataset" else []
            if not sentence_matches and not dynamic_matches:
                continue
            for canonical, raw_value in sentence_matches:
                ref = make_signal_evidence_ref(canonical, raw_value, segment, quote=sentence)
                key = canonical.casefold()
                current = matches_by_key.get(key)
                priority = signal_source_priority(segment.source)
                if current is None or priority > current[0]:
                    matches_by_key[key] = (priority, match_order, ref)
                match_order += 1
            for dynamic_value in dynamic_matches:
                ref = make_signal_evidence_ref(dynamic_value, dynamic_value, segment, quote=sentence)
                key = dynamic_value.casefold()
                current = matches_by_key.get(key)
                priority = signal_source_priority(segment.source)
                if current is None or priority > current[0]:
                    matches_by_key[key] = (priority, match_order, ref)
                match_order += 1
    ordered_matches = sorted(matches_by_key.values(), key=lambda item: item[1])
    evidence_refs = [item[2] for item in ordered_matches]
    if not evidence_refs:
        return "", None
    value = ", ".join(ref.canonical_value for ref in evidence_refs)
    primary_ref = max(
        evidence_refs,
        key=lambda ref: (
            signal_source_priority(ref.source),
            1 if ref.page is not None else 0,
        ),
    )
    evidence = make_signal_evidence(
        field_name,
        value,
        ", ".join(ref.raw_value for ref in evidence_refs),
        EvidenceSegment(
            source=primary_ref.source,
            section=primary_ref.section,
            page=primary_ref.page,
            text=primary_ref.quote,
        ),
        quote=primary_ref.quote,
        evidence_refs=evidence_refs,
    )
    return value, evidence


def extract_dynamic_dataset_names(sentence: str) -> list[str]:
    patterns = [
        r"\b(?:datasets?|benchmarks?|evaluation sets?)\s*(?:include|includes|are|is|used|:)\s*([^.;。！？!?]{2,180})",
        r"\b(?:evaluate|evaluates|evaluated|evaluation)\s+(?:our\s+(?:method|model)\s+)?on\s+([^.;。！？!?]{2,180})",
        r"\bexperiments?\s+(?:are\s+)?(?:conducted|performed|run)\s+on\s+([^.;。！？!?]{2,180})",
    ]
    generic_values = {
        "benchmark",
        "benchmarks",
        "dataset",
        "datasets",
        "evaluation set",
        "evaluation sets",
        "multiple benchmarks",
        "several benchmarks",
        "standard benchmarks",
        "various benchmarks",
        "various datasets",
    }
    resource_pattern = re.compile(
        r"\b(?:gpu|gpus|a100|h100|v100|tpu|cuda|cpu|cpus|gb|gib|"
        r"batch(?:\s+size)?|epochs?|learning\s+rate|parameters?|flops?|"
        r"nodes?|machines?|servers?|workers?)\b",
        flags=re.IGNORECASE,
    )
    values: list[str] = []
    for pattern in patterns:
        match = re.search(pattern, sentence, flags=re.IGNORECASE)
        if not match:
            continue
        raw_value = re.sub(
            r"\b(?:datasets?|benchmarks?|evaluation sets?)\b\s*$",
            "",
            normalize_space(match.group(1)),
            flags=re.IGNORECASE,
        )
        for candidate in re.split(r"\s*(?:,|;|\band\b|&)\s*", raw_value, flags=re.IGNORECASE):
            cleaned = re.sub(r"^(?:the|our|three|two|several|multiple)\s+", "", candidate, flags=re.IGNORECASE)
            cleaned = re.sub(r"\s+(?:dataset|benchmark|evaluation set)$", "", cleaned, flags=re.IGNORECASE)
            cleaned = cleaned.strip(" ()[]{}:,-")
            lower = cleaned.lower()
            if (
                not cleaned
                or lower in generic_values
                or len(cleaned) > 64
                or len(cleaned.split()) > 5
                or not re.search(r"[A-Z0-9-]", cleaned)
                or resource_pattern.search(cleaned)
                or re.fullmatch(r"\d+(?:\.\d+)?\s*[A-Za-z0-9-]+", cleaned)
            ):
                continue
            values.append(cleaned)
    return unique_preserve_order(values)


def extract_baseline_signal_from_segments(
    segments: list[EvidenceSegment],
) -> tuple[str, SignalEvidence | None]:
    patterns = [
        r"\b[Bb]aselines?\s*(?:include|are|:)\s*([^.;。！？!?]{2,360})",
        r"\b[Cc]ompared\s+(?:with|against|to)\s+([^.;。！？!?]{2,140})",
        r"\b[Cc]omparison\s+(?:with|against|to)\s+([^.;。！？!?]{2,140})",
        r"\b[Oo]utperform(?:s|ed|ing)?\s+([^.;。！？!?]{2,120})",
        r"\bvs\.?\s+([^.;。！？!?]{2,100})",
    ]
    for segment in segments:
        if segment.section not in {"abstract", "method", "experiments", "results", "unknown"}:
            continue
        for quote in split_sentences(segment.text):
            if is_prior_work_sentence(quote) or excludes_evaluation(quote):
                continue
            searchable_text = re.sub(r"(?<=\d)\.(?=\d)", "__DECIMAL_DOT__", quote)
            for pattern in patterns:
                match = re.search(pattern, searchable_text)
                if not match:
                    continue
                raw_value = match.group(1).replace("__DECIMAL_DOT__", ".")
                baseline_names = extract_baseline_names(raw_value)
                if not baseline_names:
                    continue
                canonical_value = ", ".join(baseline_names)
                value = f"Baseline evidence: {canonical_value}"
                evidence_refs = [
                    make_signal_evidence_ref(
                        baseline_name,
                        baseline_name,
                        segment,
                        quote=quote,
                    )
                    for baseline_name in baseline_names
                ]
                return value, make_signal_evidence(
                    "baseline",
                    value,
                    canonical_value,
                    segment,
                    quote=quote,
                    evidence_refs=evidence_refs,
                )
    return "", None


def extract_claim_signal_from_segments(
    segments: list[EvidenceSegment],
    title: str,
) -> tuple[str, SignalEvidence | None]:
    for segment in segments:
        if segment.section not in {"abstract", "experiments", "results", "conclusion", "unknown"}:
            continue
        for sentence in split_sentences(segment.text):
            if not re.match(r"^\s*claim\s*[:：]\s*\S+", sentence, flags=re.IGNORECASE):
                continue
            value = f"核心 claim 证据：{sentence}"
            return value, make_signal_evidence("claim", value, sentence, segment)
    hit = find_ranked_own_sentence(
        segments,
        purpose="claim",
        allowed_sections={"abstract", "experiments", "results", "conclusion", "unknown"},
    )
    if hit:
        segment, sentence = hit
        value = f"核心 claim 证据：{sentence}"
        return value, make_signal_evidence("claim", value, sentence, segment)
    return "", None


def extract_own_limitation_signal(
    segments: list[EvidenceSegment],
) -> tuple[str, SignalEvidence | None]:
    for segment in segments:
        if segment.section not in {"abstract", "limitations", "results", "conclusion", "unknown"}:
            continue
        sentences = split_sentences(segment.text)
        for index, sentence in enumerate(sentences):
            lower = sentence.lower()
            if is_prior_work_sentence(sentence):
                continue
            resolution_statement = bool(
                re.search(
                    r"\b(?:to|we|our (?:method|approach|model))\s+"
                    r"(?:address|overcome|mitigate|solve|resolve|alleviate)\b.{0,60}"
                    r"\b(?:limitation|shortcoming|issue|problem|gap)\b",
                    lower,
                )
            ) or bool(
                re.search(
                    r"\b(?:address|overcome|mitigate|solve|resolve|alleviate)\s+"
                    r"(?:this|the|these|such)\s+(?:limitation|shortcoming|issue|problem|gap)\b",
                    lower,
                )
            )
            owned_statement = any(marker in lower for marker in OWN_LIMITATION_MARKERS)
            if resolution_statement and not owned_statement:
                continue
            explicit_section = segment.section == "limitations" and any(
                marker in lower
                for marker in [
                    "limitation",
                    "limited",
                    "cannot",
                    "we do not",
                    "failure",
                    "fails",
                    "challenge",
                ]
            )
            explicit_limitation = (
                ("limitation" in lower or "limited to" in lower)
                and any(owner in lower for owner in ["our ", "we ", "this work", "this method", "this approach", "this model"])
            )
            explicit_failure = bool(
                re.search(
                    r"\b(?:our (?:method|approach|model|system|framework)|we)\b"
                    r".{0,80}\b(?:fail|fails|failed|cannot|do not)\b",
                    lower,
                )
            )
            if not (explicit_section or owned_statement or explicit_limitation or explicit_failure):
                continue
            quote = sentence
            if is_generic_limitation_lead(sentence):
                follow_ups = sentences[index + 1 : index + 3]
                if not follow_ups or not is_specific_limitation_sentence(follow_ups[0]):
                    continue
                if len(follow_ups) == 2 and not is_specific_limitation_sentence(follow_ups[1]):
                    follow_ups.pop()
                quote = normalize_space(" ".join([sentence, *follow_ups]))
            elif not is_specific_limitation_sentence(sentence):
                continue
            value = f"本论文自身局限：{quote}"
            return value, make_signal_evidence("limitation", value, quote, segment, quote=quote)
    return "", None


def is_generic_limitation_lead(sentence: str) -> bool:
    lower = normalize_space(sentence).lower().rstrip(".;:。；：")
    generic_patterns = [
        r"\b(?:our|this) (?:method|approach|model|system|framework|work|paper|research)"
        r".{0,30}\b(?:has|have|faces?|contains?|still has)\b.{0,15}\blimitations?\b$",
        r"\b(?:there are|we identify|we acknowledge)\b.{0,20}\b(?:two|three|several|some)?\s*limitations?\b$",
        r"\b(?:although|while|despite)\b.{0,100}\b(?:has|have|faces?)\b.{0,15}\blimitations?\b$",
        r"\b(?:a|one|the) (?:key |main |important )?limitation remains\b$",
    ]
    return any(re.search(pattern, lower) for pattern in generic_patterns)


def is_specific_limitation_sentence(sentence: str) -> bool:
    lower = normalize_space(sentence).lower()
    if not lower or is_generic_limitation_lead(sentence):
        return False
    if re.match(r"^(?:future work|in future work|we plan to|we will)\b", lower):
        return False
    specific_patterns = [
        r"\blimited (?:to|by|in)\b.{3,}",
        r"\brestricted to\b.{3,}",
        r"\b(?:cannot|can't|unable to|fail(?:s|ed)? to|struggle(?:s|d)? to)\b.{3,}",
        r"\b(?:does not|do not|cannot)\s+(?:support|handle|generalize|transfer|verify|cover|capture)\b.{3,}",
        r"\bonly\s+(?:supports?|covers?|evaluates?|handles?|works? (?:for|on|with))\b.{3,}",
        r"\b(?:suffers?|degrades?|breaks?|fails?)\s+(?:under|on|when|for|with)\b.{3,}",
        r"\b(?:depends?|relies?)\s+(?:on|upon)\b.{3,}",
        r"\b(?:limitation|drawback|weakness|shortcoming)\s+(?:is|comes from|lies in)\b.{3,}",
        r"\bremains? (?:a )?(?:challenge|challenging|unresolved)\b.{3,}",
    ]
    return any(re.search(pattern, lower) for pattern in specific_patterns)


def extract_prior_work_limitation_signal(
    segments: list[EvidenceSegment],
) -> tuple[str, SignalEvidence | None]:
    strong_markers = [
        "suffer",
        "fail",
        "cannot",
        "limitation",
        "limited",
        "inadequate",
        "brittle",
        "shortcut",
        "bias",
        "gap",
        "stateless",
        "from scratch",
        "discard",
    ]
    antecedent_markers = [
        "method",
        "approach",
        "model",
        "framework",
        "system",
        "agent",
        "prior work",
        "previous work",
        "existing work",
    ]
    for segment in segments:
        if segment.section not in {"abstract", "introduction", "related_work", "unknown"}:
            continue
        sentences = split_sentences(segment.text)
        for index, sentence in enumerate(sentences):
            lower = sentence.lower()
            if not any(marker in lower for marker in strong_markers):
                continue
            explicit_owner = any(owner in lower for owner in PRIOR_WORK_MARKERS)
            previous = sentences[index - 1] if index > 0 else ""
            previous_lower = previous.lower()
            contextual_owner = bool(
                previous
                and any(marker in previous_lower for marker in antecedent_markers)
                and (
                    re.search(r"\b(?:they|these|such|those)\b", lower)
                    or lower.startswith(("however", "but ", "yet ", "nevertheless"))
                )
            )
            if explicit_owner or contextual_owner:
                value = f"已有研究不足：{sentence}"
                quote = normalize_space(f"{previous} {sentence}") if contextual_owner else sentence
                return value, make_signal_evidence(
                    "prior_work_limitation",
                    value,
                    sentence,
                    segment,
                    quote=quote,
                )
    return "", None


def find_ranked_own_sentence(
    segments: list[EvidenceSegment],
    *,
    purpose: str,
    allowed_sections: set[str],
) -> tuple[EvidenceSegment, str] | None:
    title = next((segment.text for segment in segments if segment.source == "metadata.title"), "")
    title_identifiers = {
        token.lower()
        for token in re.findall(
            r"(?<![A-Za-z0-9])(?:[A-Z][A-Z0-9-]{3,}|[A-Z][A-Za-z0-9-]*[A-Z][A-Za-z0-9-]*)(?![A-Za-z0-9])",
            title,
        )
        if token.lower()
        not in {
            "this",
            "with",
            "from",
            "vqa",
            "llm",
            "vlm",
            "lvlm",
            "mllm",
            "clip",
        }
    }
    ranked: list[tuple[int, int, EvidenceSegment, str]] = []
    for segment_index, segment in enumerate(segments):
        if segment.section not in allowed_sections:
            continue
        for sentence in split_sentences(segment.text):
            lower = sentence.lower()
            if purpose in {"method", "benchmark"} and excludes_method(sentence):
                continue
            if purpose == "method" and is_method_configuration_sentence(sentence):
                continue
            if re.search(
                r"\bwe\s+(?:first\s+)?(?:introduce|present|provide|describe)\b"
                r".{0,50}\b(?:experimental|implementation)\s+(?:setup|details?|settings?|results?)\b",
                lower,
            ):
                continue
            own_method = bool(
                re.search(
                    r"\b(?:we|this (?:paper|work)|our (?:method|approach|framework|model|system|algorithm))\b"
                    r".{0,80}\b(?:propose|introduce|present|develop|design|build|construct|use|employ|consist|comprise)",
                    lower,
                )
            ) or bool(
                re.search(
                    r"\bwe\s+(?:propose|introduce|present|develop|design|build|construct)\b",
                    lower,
                )
            )
            named_method = any(
                re.search(r"(?<![a-z0-9])" + re.escape(identifier) + r"(?![a-z0-9])", lower)
                and re.search(
                    r"\b(?:decomposes?|allocates?|retrieves?|suppresses?|aligns?|optimizes?|"
                    r"intervenes?|aggregates?|routes?|updates?|stores?|selects?|generates?|"
                    r"adapts?|enables?|consists?|comprises?)\b",
                    lower,
                )
                for identifier in title_identifiers
            )
            own_method = own_method or named_method
            own_claim = bool(
                re.search(
                    r"\bwe\s+(?:show|demonstrate|find|reveal|observe|achieve|outperform)\b",
                    lower,
                )
            ) or bool(
                re.search(
                    r"\bour (?:method|approach|framework|model|system|algorithm)\b"
                    r".{0,100}\b(?:improves?|outperforms?|achieves?|reduces?|mitigates?)\b",
                    lower,
                )
            )
            benchmark_ownership = bool(re.search(_CONTRIBUTIONS["benchmark"], lower))
            prior_work = is_prior_work_sentence(sentence)
            if purpose == "method":
                relevant = own_method and not benchmark_ownership
            elif purpose == "benchmark":
                relevant = benchmark_ownership
            else:
                relevant = own_claim
            if not relevant or prior_work:
                continue
            score = 8
            if segment.source == "pdf.full_text":
                score += 4
            if segment.section == "method" and purpose == "method":
                score += 5
            if segment.section in {"results", "conclusion"} and purpose == "claim":
                score += 5
            if segment.section == "abstract":
                score += 3
            if purpose == "method":
                if re.search(r"\b(?:propose|introduce|develop|design)\b", lower):
                    score += 4
                elif re.search(r"\b(?:present|build|construct)\b", lower):
                    score += 3
                if named_method:
                    score += 5
                if re.search(
                    r"\b(?:decomposes?|allocates?|retrieves?|suppresses?|aligns?|optimizes?|"
                    r"intervenes?|aggregates?|routes?|updates?|stores?|selects?|generates?|adapts?|enables?)\b",
                    lower,
                ):
                    score += 4
                if re.search(r"\b(?:use|employ)\b", lower):
                    score -= 2
                if any(
                    re.search(r"(?<![a-z0-9])" + re.escape(identifier) + r"(?![a-z0-9])", lower)
                    for identifier in title_identifiers
                ):
                    score += 6
            if re.search(r"\[[0-9,\s-]+\]", sentence):
                score -= 2
            ranked.append((score, -segment_index, segment, sentence))
    if not ranked:
        return None
    _score, _order, segment, sentence = max(ranked, key=lambda item: (item[0], item[1]))
    return segment, sentence


def is_method_configuration_sentence(sentence: str) -> bool:
    lower = normalize_space(sentence).lower()
    configuration_patterns = [
        r"\b(?:backbone|resolution|image size|input size|embedding dimension|hidden size)\b",
        r"\b(?:batch size|learning rate|weight decay|epochs?|warmup|optimizer)\b",
        r"\b(?:parameters?|flops?|fps|a100|h100|v100|tpu|cuda)\b",
        r"\b(?:we use|we employ)\b.{0,80}\b(?:as (?:the )?(?:backbone|encoder|decoder|baseline)|for comparison)\b",
        r"\b(?:respectively|pre-?trained|initialized from)\b",
    ]
    if any(re.search(pattern, lower) for pattern in configuration_patterns):
        return True
    numeric_tokens = re.findall(r"(?<![A-Za-z])\d+(?:\.\d+)?(?:[A-Za-z]+)?", sentence)
    return len(numeric_tokens) >= 4 and not re.search(
        r"\b(?:improve|reduce|outperform|achieve|gain)\b",
        lower,
    )


def excludes_method(sentence: str) -> bool:
    return bool(re.search(
        r"\b(?:not|never|cannot|neither)\s+(?:explicitly\s+)?(?:propose|introduce|use|employ|"
        r"define|present|build|construct|design|apply|develop|release)\b|"
        r"\bwe (?:introduce|present|propose|develop|use|define) (?:no|neither|(?:a )?comparison of)\b|"
        r"(?:我们|本文)(?:并未|不|没有|未)(?:提出|设计|采用|定义)", sentence, re.I,
    ))


def excludes_evaluation(sentence: str) -> bool:
    # A negative result is still a result. Reject excluded settings, not "did not improve".
    return bool(re.search(
        r"\b(?:not|never|cannot|neither)\s+(?:been |be )?(?:evaluat|compar|test|measur|report|"
        r"train|includ|us(?:e|ing))|\b(?:excluding|except for|not on|without evaluating)\b|"
        r"(?:不|未|没有)(?:在.{1,40}上)?(?:评估|测试|使用|报告|比较)", sentence, re.I,
    ))


def is_prior_work_sentence(sentence: str) -> bool:
    lower = normalize_space(sentence).lower()
    prior_subjects = [
        "existing method",
        "existing approach",
        "previous method",
        "previous approach",
        "prior work",
        "prior method",
        "previous work",
        "previous study",
        "earlier work",
        "prior studies",
        "et al.",
        "已有研究",
        "前人工作",
        "other method",
        "several approach",
        "recent method",
        "current method",
        "conventional method",
    ]
    background_openers = [
        "although several",
        "although existing",
        "while existing",
        "despite recent",
        "methods such as",
        "approaches such as",
    ]
    return any(marker in lower for marker in [*prior_subjects, *background_openers])


def extract_baseline_names(raw_value: str) -> list[str]:
    normalized = normalize_space(raw_value)
    normalized = re.sub(r"\bLLaV\s+A(?=[-\s]?\d|\b)", "LLaVA", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"\[[0-9,\s-]+\]", " ", normalized)
    found: list[tuple[int, str]] = []
    occupied: list[tuple[int, int]] = []
    aliases = sorted(
        (
            (canonical, alias)
            for canonical, variants in BASELINE_ALIASES.items()
            for alias in variants
        ),
        key=lambda item: len(item[1]),
        reverse=True,
    )
    for canonical, alias in aliases:
        pattern = r"(?<![A-Za-z0-9])" + re.escape(alias) + r"(?![A-Za-z0-9.-])"
        for match in re.finditer(pattern, normalized, flags=re.IGNORECASE):
            if any(start < match.end() and match.start() < end for start, end in occupied):
                continue
            found.append((match.start(), canonical))
            occupied.append((match.start(), match.end()))

    dataset_keys = {name.lower() for name in DATASET_NAMES}
    generic_tokens = {
        "baseline",
        "baselines",
        "method",
        "methods",
        "model",
        "models",
        "accuracy",
        "margin",
        "score",
        "state-of-the-art",
        "vlm",
        "vlms",
        "lvlm",
        "lvlms",
    }
    for match in re.finditer(
        r"(?<![A-Za-z0-9])(?:[A-Z]{2,}[A-Za-z0-9.-]*|[A-Z][a-z]+[A-Z][A-Za-z0-9.-]*)(?![A-Za-z0-9])",
        normalized,
    ):
        if any(start < match.end() and match.start() < end for start, end in occupied):
            continue
        token = match.group(0).strip(".,:;()[]")
        lower = token.lower()
        if (
            not token
            or lower in dataset_keys
            or lower in generic_tokens
            or re.fullmatch(r"\d+(?:\.\d+)?", token)
        ):
            continue
        found.append((match.start(), token))
    return unique_preserve_order([value for _offset, value in sorted(found, key=lambda item: item[0])])[:8]


def make_signal_evidence(
    field_name: str,
    canonical_value: str,
    raw_value: str,
    segment: EvidenceSegment,
    *,
    quote: str | None = None,
    evidence_refs: list[SignalEvidenceRef] | None = None,
) -> SignalEvidence:
    refs = evidence_refs or [
        make_signal_evidence_ref(
            canonical_value,
            raw_value,
            segment,
            quote=quote,
        )
    ]
    has_validation_error = bool(
        any(ref.validation_errors for ref in refs)
    )
    sources = {ref.source for ref in refs}
    availability = (
        "invalid"
        if has_validation_error
        else "verified"
        if refs and sources == {"pdf.full_text"}
        else "partial"
    )
    return SignalEvidence(
        field=field_name,
        canonical_value=canonical_value,
        raw_value=raw_value,
        source=segment.source,
        section=segment.section,
        page=segment.page,
        quote=quote or raw_value,
        confidence=(
            "high"
            if segment.source == "pdf.full_text"
            else "medium"
            if segment.source == "metadata.abstract"
            else "low"
        ),
        validation_errors=[],
        evidence_refs=refs,
        availability=availability,
    )


def make_signal_evidence_ref(
    canonical_value: str,
    raw_value: str,
    segment: EvidenceSegment,
    *,
    quote: str | None = None,
) -> SignalEvidenceRef:
    return SignalEvidenceRef(
        canonical_value=canonical_value,
        raw_value=raw_value,
        source=segment.source,
        section=segment.section,
        page=segment.page,
        quote=quote or raw_value,
        confidence=(
            "high"
            if segment.source == "pdf.full_text"
            else "medium"
            if segment.source == "metadata.abstract"
            else "low"
        ),
        validation_errors=[],
    )


def signal_source_priority(source: str) -> int:
    if source == "pdf.full_text":
        return 3
    if source == "metadata.abstract":
        return 2
    if source == "metadata.title":
        return 1
    return 0


# A title can identify a subject, not an author's contribution. Require a
# self-description and retain the complete matching sentence for every label.
_CONTRIBUTIONS = {
    "survey": r"\b(?:we (?:survey|review) (?:the )?(?:literature|field|research|studies)|"
              r"(?:we|this (?:paper|work)) (?:provide|conduct|present|offer|introduce)s? "
              r"(?:an? |the )?(?:comprehensive |systematic )?(?:survey|review|overview|taxonomy))\b",
    "benchmark": r"\bwe (?:introduce|present|build|construct|release|develop) "
                 r"(?:(?!(?:for|on|with|using|and|to|from|existing)\b)[\w-]+,? ){0,7}"
                 r"(?:benchmark|dataset|evaluation (?:protocol|suite|set))\b",
    "analysis": r"\b(?:we (?:analyze|analyse|investigate|characterize|examine)|"
                r"this (?:paper|work) (?:analyzes|analyses|investigates|characterizes|examines))\b",
    "system": r"\bwe (?:propose|build|develop|introduce|present|design) (?:an? |the )?"
              r"(?:[\w-]+ ){0,3}(?:agent|system|scheduler|orchestrator)\b",
    "method": r"\bwe (?:propose|introduce|present|develop|design)\b"
              r"(?![^.!?]{0,70}(?:experimental setup|related work|paper organization))|"
              r"(?:本文|我们)(?:提出|设计|开发)",
}


def extract_contribution(segments: list[EvidenceSegment]) -> tuple[str, SignalEvidence | None]:
    for segment in sorted(segments, key=lambda s: signal_source_priority(s.source), reverse=True):
        if segment.section not in {"abstract", "introduction", "method", "conclusion", "unknown"}:
            continue
        for sentence in split_sentences(segment.text):
            if is_prior_work_sentence(sentence) or excludes_method(sentence):
                continue
            for kind, pattern in _CONTRIBUTIONS.items():
                if re.search(pattern, sentence, re.I):
                    return kind, make_signal_evidence("contribution", kind, sentence, segment)
    return "unknown", None


def extract_task_signal_from_segments(
    segments: list[EvidenceSegment], title: str,
) -> tuple[str, SignalEvidence | None]:
    """Only use a title-derived task with a passage actually containing it."""
    match = re.search(r"\bfor\s+([^:.;!?]{4,120})", title, re.I)
    phrase = match.group(1) if match else ""
    ranked = []
    for segment in segments:
        if segment.section not in {"abstract", "introduction", "method", "unknown", "title"}:
            continue
        for sentence in split_sentences(segment.text):
            if is_prior_work_sentence(sentence):
                continue
            explicit = re.search(
                r"\bwe (?:study|investigate|analyze|analyse|address|tackle|examine|focus on|aim to|seek to)\b|"
                r"\bthis (?:paper|work) (?:studies|investigates|analyzes|addresses|examines|focuses on)\b|"
                r"\b(?:task|problem|goal|objective) (?:is|of this work|we address)\b|"
                r"(?:本文|我们)(?:研究|关注|针对)", sentence, re.I,
            )
            contains_phrase = phrase and phrase.casefold() in sentence.casefold()
            if not explicit and not contains_phrase:
                continue
            priority = signal_source_priority(segment.source) + (5 if explicit else 0)
            value = phrase if contains_phrase else sentence
            ranked.append((priority, value, sentence, segment))
    if not ranked:
        return "", None
    _, value, sentence, segment = max(ranked, key=lambda item: item[0])
    return value, make_signal_evidence("task", value, sentence, segment, quote=sentence)


def extract_context_signals(segments: list[EvidenceSegment]) -> dict[str, SignalEvidence]:
    """Keep an author's mathematical assertion distinct from its actual expression."""
    found: dict[str, SignalEvidence] = {}
    for segment in sorted(segments, key=lambda s: signal_source_priority(s.source), reverse=True):
        if segment.section not in {"method", "abstract", "introduction", "experiments", "results", "unknown", "theory"}:
            continue
        sentences = split_sentences(segment.text)
        for index, sentence in enumerate(sentences):
            if is_prior_work_sentence(sentence):
                continue
            if re.search(
                r"\b(?:we|our|this (?:paper|work))\b.{0,120}\b(?:loss(?: function)?|theorems?|"
                r"lemma|corollary|objective function|proof|convergence bound)\b|"
                r"(?:本文|我们).{0,60}(?:损失函数|定理|引理|收敛界|证明)", sentence, re.I,
            ) and "math" not in found:
                found["math"] = make_signal_evidence("math", sentence, sentence, segment)
            if excludes_method(sentence):
                continue
            if "procedure" not in found and re.search(
                r"\b(?:to (?:reproduce|implement) our [^,]+(?=,)|we (?:first |then )?(?:apply|compute|route|"
                r"schedule|encode|decode|convolve|transform|aggregate)|our [\w-]+ (?:schedules|routes|"
                r"computes|applies|maps|selects|retrieves|consists))\b|"
                r"(?:我们|本文)(?:首先|随后|接着|采用|计算|将)", sentence, re.I,
            ):
                found["procedure"] = make_signal_evidence("procedure", sentence, sentence, segment)
            if "formula" not in found and has_defined_expression(sentence):
                quote = sentence
                if index + 1 < len(sentences) and re.match(r"^(?:where\b|其中)", sentences[index+1], re.I):
                    quote += " " + sentences[index+1]
                found["formula"] = make_signal_evidence("formula", quote, quote, segment)
    return found


def has_defined_expression(sentence: str) -> bool:
    if not re.search(r"\b(?:define[ds]?|denote[sd]?|objective|loss|equation|where|given by)\b|定义|其中|损失", sentence, re.I):
        return False
    # An equality in a settings table (batch size = 16) is not a definition.
    return bool(re.search(
        r"(?<!\w)(?:[A-Za-zΑ-ω](?:_\w+)?|\\[a-z]+)(?:\([^)]{1,48}\))?\s*(?:=|:=|≔|≤|≥)\s*"
        r"(?:[A-Za-zΑ-ω\\∑√∫|({]|[-.\d ]+[*×/+\-^])", sentence,
    ))


def split_sentences(text: str) -> list[str]:
    return evidence_sentences(normalize_space(text))


def has_signal(value: str) -> bool:
    normalized = normalize_space(value)
    return bool(normalized) and not normalized.startswith(INSUFFICIENT_PREFIX)


def has_verified_signals(signals: PaperSignals, *fields: str) -> bool:
    return all(
        (evidence := signals.signal_evidence.get(field_name)) is not None
        and evidence.availability == "verified"
        and not evidence.validation_errors
        for field_name in fields
    )


def academic_signal_text(value: str) -> str:
    """Return research-facing content without extractor/debug prefixes."""
    normalized = normalize_space(value)
    if (
        not normalized
        or normalized.startswith(INSUFFICIENT_PREFIX)
        or normalized.startswith(("无法判断", "未识别", "未发现"))
    ):
        return ""
    return re.sub(
        r"^(?:方法证据|核心 claim 证据|本论文自身局限|已有研究不足|贡献证据|Baseline evidence)\s*[：:]\s*",
        "",
        normalized,
        flags=re.IGNORECASE,
    ).strip()


def unique_preserve_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def build_math_section(signals: PaperSignals) -> str:
    claim = signals.signal_evidence.get("math")
    formula = signals.signal_evidence.get("formula")
    lines = []
    if claim and (not formula or claim.quote not in formula.quote):
        origin = "补充文本（未核验）" if claim.source == "user.supplemental_text" else "作者报告（原文）"
        lines.append(f"{origin}：{claim.quote}")
    if formula:
        origin = "补充文本（未核验）" if formula.source == "user.supplemental_text" else "原文"
        lines.append(f"{origin}公式及适用语境：{formula.quote}")
        # Only verbalize a complete, unambiguous binary expression. Keep all
        # variable meanings and scope restrictions in the original quote.
        binary = re.search(
            r"(?<![\w+\-*/])([A-Za-zΑ-ω])\s*(?::?=|≔)\s*([A-Za-zΑ-ω])\s*([+\-×])\s*"
            r"([A-Za-zΑ-ω])(?=\s*(?:[,，]\s*(?:where\b|其中)|[.。]?$))", formula.quote,
        )
        if binary and not re.search(r"[\w)]\s*[-+×*/]\s*$", formula.quote[:binary.start()]):
            result, left, operator, right = binary.groups()
            relation = {"+": "和", "-": "差", "×": "积"}[operator]
            lines.append(f"按原式，{result} 是 {left} 与 {right} 的{relation}。")
        lines.append("这里只展示原文给出的关系，不代表推导或证明已经验证。")
    else:
        lines.append("未定位到可核验公式。")
        if claim:
            lines.append("上述表述不等同于公式、推导或证明本身。")
    return "\n".join(lines)


def compose_sections(signals: PaperSignals, level: str, title: str) -> list[PaperCardSection]:
    """Compose the reading and its source links together, never infer a domain from keywords."""
    sections = {key: PaperCardSection(key, name, "") for key, name in SECTION_TITLES}
    if level == "metadata_only":
        sections["research_problem"].content = f"标题：{title}"
        return list(sections.values())

    sources = signals.signal_evidence

    def add(key: str, kind: str, content: str, *fields: str) -> None:
        if not content:
            return
        section = sections[key]
        section.content = content
        section.evidence_fields = [field for field in fields if field in sources]
        if section.evidence_fields and all(
            ref.source not in {"user.supplemental_text", "metadata.title"}
            for field in section.evidence_fields for ref in sources[field].evidence_refs
        ):
            section.kind = kind

    def report(key: str, kind: str, labels: dict[str, str]) -> None:
        lines = []
        seen = set()
        for field, label in labels.items():
            if field not in sources:
                continue
            source = sources[field]
            for ref in source.evidence_refs:
                if not ref.quote or ref.quote in seen:
                    continue
                seen.add(ref.quote)
                if ref.source == "user.supplemental_text":
                    lines.append(f"补充材料（未核验）：{ref.quote}")
                    continue
                prefix = {
                    "metadata.title": "标题",
                    "metadata.abstract": "摘要",
                    "pdf.full_text": "正文",
                }[ref.source]
                lines.append(f"{label}（{prefix}）：{ref.quote}")
        add(key, kind, "\n".join(lines), *labels)

    report("research_problem", "author_report", {"task": "研究对象", "contribution": "作者描述的工作"})
    report("prior_work", "prior_work", {"prior_work_limitation": "论文对已有工作的评价"})
    report("method_pipeline", "author_report", {"procedure": "操作步骤", "method": "方法表述"})
    add("math_theory", "author_report", build_math_section(signals), "math", "formula")
    report("experiment_logic", "author_report", {
        "dataset": "评测材料", "metric": "评估指标", "baseline": "对照设置", "claim": "作者报告的结果",
    })
    report("takeaways", "author_report", {"claim": "主要结果", "limitation": "作者说明的限制"})

    if level != "full_text":
        return list(sections.values())

    # Suggestions require their own supporting facts. They are not input to
    # the signal extractor and cannot authorize downstream evidence.
    method = academic_signal_text(signals.method)
    metric, dataset = signals.metric, signals.dataset
    claim = academic_signal_text(signals.claim)
    if has_verified_signals(signals, "prior_work_limitation"):
        add("author_reasoning", "inference",
            f"依据（论文对已有工作的评价）：{sources['prior_work_limitation'].quote}\n"
            "系统推断：这一限制可能是研究出发点。待检验：在所述条件下能否复现该问题，"
            "以及作者是否在动机段明确建立了这种联系。",
            "prior_work_limitation")
    if has_verified_signals(signals, "method", "procedure", "metric"):
        add("intuition", "inference",
            f"系统推断：可把这一操作作为影响指标的候选因素：{sources['procedure'].quote}\n"
            f"待检验：固定输入，比较保留与替换该操作时的 {metric}；差异不稳定则不支持该解释。",
            "method", "procedure", "metric")
    if has_verified_signals(signals, "dataset", "metric", "claim"):
        add("weakest_assumption", "inference",
            f"推断性弱假设：作者报告的结果「{claim}」在 {dataset} 的不同样本上仍可观察到。\n"
            f"待检验：固定评估流程，分组报告 {metric}；若结果只出现在某一组，不应外推。",
            "claim", "dataset", "metric")
        add("counterexample", "proposal",
            f"建议实验：在 {dataset} 中寻找不符合「{claim}」的样本，保留输入与逐例 {metric}。"
            "先核对是否满足原实验条件，再判断这些样本能否反驳该主张。",
            "claim", "dataset", "metric")
        if has_verified_signals(signals, "limitation"):
            add("follow_up", "proposal",
                f"建议实验：以原文限制「{sources['limitation'].quote}」为分组依据，"
                f"对照 {dataset} 的原评测条件，检查 {metric} 所反映的结果是否仍成立。",
                "limitation", "dataset", "metric", "claim")
        if has_verified_signals(signals, "baseline", "method") and signals.contribution_type != "survey":
            add("minimal_reproduction", "proposal",
                "建议实验（未执行）\n状态：可进入最小复现设计\n"
                f"待检验主张：{claim}\n最小数据：{dataset}\n"
                f"对照方法：{academic_signal_text(signals.baseline)}\n评价指标：{metric}\n"
                f"待复核方法：{method}\n"
                "先核对论文的数据划分、运行配置和指标定义；未定位的参数不得猜填。"
                "算力和一周内能否完成尚待确认。\n在相同样本上运行方法与对照，"
                "结果符合原主张才算支持，方向相反则不支持；条件不匹配时暂不判定。",
                "method", "claim", "dataset", "metric", "baseline")
    return list(sections.values())


def render_section_markdown(section: PaperCardSection, signals: PaperSignals) -> str:
    labels = {"author_report": "原文报告", "prior_work": "已有工作", "inference": "系统推断",
              "proposal": "建议实验", "unknown": "未确认"}
    lines = [f"## {section.title}", "", f"类型：{labels[section.kind]}", "", section.content]
    for key in section.evidence_fields:
        evidence = signals.signal_evidence[key]
        for ref in evidence.evidence_refs:
            page = f" · p.{ref.page}" if ref.page is not None else ""
            lines.append(f"- [{key}] {ref.source} · {ref.section}{page} · {evidence.availability}：{ref.quote}")
    return "\n".join(lines)


def render_card_markdown(
    card: DeepPaperCard,
    paper: dict[str, Any],
    full_text: dict[str, Any] | None = None,
) -> str:
    provenance = full_text or {}
    boundary = "" if card.evidence_level == "full_text" else evidence_boundary_sentence(card.evidence_level)
    header = [
        f"# {card_markdown_title(card.evidence_level)}",
        f"Paper: {card.paper_title}",
        f"Authors: {paper.get('authors') or 'unknown'}",
        f"Venue/Year: {paper.get('venue') or paper.get('source') or 'unknown'} / {paper.get('year') or 'unknown'}",
        f"Evidence level: {card.evidence_level}",
        f"Evidence verified: {str(card.evidence_qualification.verified).lower()}",
        f"Evidence source origin: {card.evidence_qualification.source_origin or 'none'}",
        f"Evidence qualification reason: {card.evidence_qualification.reason}",
        f"Full-text status: {provenance.get('status') or 'not_available'}",
        f"Full-text source: {provenance.get('source') or 'none'}",
        f"PDF URL: {provenance.get('pdf_url') or paper.get('pdf_url') or 'none'}",
        f"Parsed pages/chars: {provenance.get('page_count') or 0} / {provenance.get('character_count') or 0}",
        f"Full-text note: {provenance.get('error') or 'none'}",
        f"Evidence boundary: {boundary or 'PDF 文本已解析；关键 claim 仍需回原文页码、表格和公式复核。'}",
        "",
        "## Paper Signals",
        f"- Task: {card.signals.task}",
        f"- Contribution type: {card.signals.contribution_type}",
        f"- Method: {card.signals.method}",
        f"- Dataset: {card.signals.dataset}",
        f"- Metric: {card.signals.metric}",
        f"- Baseline: {card.signals.baseline}",
        f"- Claim: {card.signals.claim}",
        f"- Limitation: {card.signals.limitation}",
        f"- Missing signals: {', '.join(card.signals.missing_signals) if card.signals.missing_signals else 'none'}",
        "",
    ]
    header.extend([render_abstract_markdown(card.abstract_presentation), ""])
    sections = [render_section_markdown(section, card.signals) for section in card.sections]
    return "\n".join(header + sections)


def card_markdown_title(evidence_level: str) -> str:
    if evidence_level == "full_text":
        return "Full-text Paper Card"
    if evidence_level == "abstract_only":
        return "Abstract-level Paper Card"
    if evidence_level == "supplemental_text":
        return "Supplemental-text Paper Card"
    return "Metadata Reading Outline"


def render_card_json(
    card: DeepPaperCard,
    paper: dict[str, Any],
    full_text: dict[str, Any] | None = None,
    updated_at: str = "",
) -> str:
    paper_id = paper.get("id") or ""
    return json.dumps(
        {
            "schema_version": "paper_card.v2",
            "paper_id": paper_id,
            "updated_at": updated_at,
            "paper": {
                "id": paper_id,
                "project_id": paper.get("project_id") or "",
                "title": paper.get("title") or card.paper_title,
                "authors": paper.get("authors") or "",
                "abstract": paper.get("abstract") or "",
                "year": paper.get("year") or "",
                "type": paper.get("type") or "",
                "venue": paper.get("venue") or "",
                "source": paper.get("source") or "",
                "url": paper.get("url") or "",
                "pdf_url": paper.get("pdf_url") or "",
                "priority": paper.get("priority") or "",
            },
            "card": card.to_dict(),
            "evidence_level": card.evidence_level,
            "evidence_quality": card.evidence_level,
            "evidence_qualification": card.evidence_qualification.model_dump(),
            "full_text": full_text or {
                "status": "not_available",
                "pdf_url": paper.get("pdf_url") or "",
                "source": "",
                "page_count": 0,
                "character_count": 0,
                "error": "",
            },
        },
        ensure_ascii=False,
        indent=2,
    )


def paper_slug(title: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return normalized[:64] or "paper"


def normalize_space(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()
