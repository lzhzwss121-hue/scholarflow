from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from pydantic import ValidationError

from scholarflow_api.baseline_map import BaselineMap
from scholarflow_api.evidence import (
    EvidencePack, EvidenceSnippet, build_grounding_summary, build_paper_evidence_pack,
)
from scholarflow_api.paper_card import PaperSignals, build_evidence_segments, split_sentences
from scholarflow_api.schemas import SignalEvidence
from scholarflow_api.text_utils import normalize_space


@dataclass
class ResearchSightJudgment:
    field: str
    evidence_snippet_id: str
    confidence: str
    rationale: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ResearchSight:
    motivation_sharpness: str
    solution_elegance: str
    evaluation_integrity: str
    paradigm_inspiration: str
    why_good: str
    why_not_good: str
    better_angle: str
    baseline_comparison: str
    next_step_proposal: str
    evidence_pack: EvidencePack
    critique_evidence: list[ResearchSightJudgment]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["evidence_pack"] = self.evidence_pack.to_dict()
        data["critique_evidence"] = [judgment.to_dict() for judgment in self.critique_evidence]
        return data


_SIGNAL_KINDS = {
    "task": "problem",
    "contribution": "context",
    "method": "method",
    "procedure": "method",
    "math": "method",
    "formula": "method",
    "claim": "evaluation",
    "dataset": "evaluation",
    "metric": "evaluation",
    "baseline": "evaluation",
    "limitation": "risk",
    "prior_work_limitation": "context",
}


def _source_quotes(paper: dict[str, Any]) -> set[tuple[str, str, int | None, str]]:
    """Index complete statements by source/page/section, never by a shared token.

    Formula definitions and explicitly enumerated limitations may span two
    or three adjacent sentences in a single paper-card segment.
    """
    raw = paper.get("full_text")
    segments = build_evidence_segments(
        "", normalize_space(paper.get("abstract")), raw if isinstance(raw, str) else "",
    )
    quotes = set()
    for segment in segments:
        sentences = split_sentences(segment.text)
        for index in range(len(sentences)):
            for length in range(1, min(3, len(sentences) - index) + 1):
                quote = " ".join(sentences[index:index + length])
                quotes.add((segment.source, segment.section, segment.page, quote))
    return quotes


def append_signal_evidence_snippets(
    evidence_pack: EvidencePack,
    paper: dict[str, Any],
    signals: PaperSignals | dict[str, Any] | None,
) -> dict[str, list[EvidenceSnippet]]:
    """Keep original excerpts, not the extractor's label or generated section."""
    payload = signals.to_dict() if isinstance(signals, PaperSignals) else signals or {}
    entries = payload.get("signal_evidence")
    if not isinstance(entries, dict):
        return {}
    quotes = _source_quotes(paper)
    paper_id = normalize_space(paper.get("id"))
    supported: dict[str, list[EvidenceSnippet]] = {}
    for field, raw in entries.items():
        if field not in _SIGNAL_KINDS:
            continue
        try:
            signal = SignalEvidence.model_validate(raw)
        except ValidationError:
            continue
        if (signal.field != field or (signal.paper_id and signal.paper_id != paper_id)
                or signal.availability in {"missing", "invalid"}
                or signal.validation_errors or not signal.quote):
            continue
        refs = signal.evidence_refs or [signal]
        for index, ref in enumerate(refs, start=1):
            if ref.paper_id and ref.paper_id != paper_id:
                continue
            quote = normalize_space(ref.quote)
            if ref.validation_errors or (ref.source, ref.section, ref.page, quote) not in quotes:
                continue
            source = ref.source
            if source == "pdf.full_text" and evidence_pack.evidence_level != "full_text":
                # Legacy callers can provide text without a trustworthy PDF
                # qualification. They may inspect it, but Memory cannot cite it.
                source = "user.supplemental_text"
            label, confidence = {
                "pdf.full_text": ("pdf", "high"),
                "metadata.abstract": ("abstract", "medium"),
                "user.supplemental_text": ("supplemental", "low"),
            }[source]
            snippet = EvidenceSnippet(
                id=f"signal_{field}_{label}_{index}",
                source=source,
                kind=_SIGNAL_KINDS[field],
                text=quote,
                note=f"PaperSignals.{field} 的定位片段；引用不代表系统判断已经证实。",
                confidence=confidence,
                section=ref.section,
                page=ref.page if source == "pdf.full_text" else None,
            )
            evidence_pack.snippets.append(snippet)
            supported.setdefault(field, []).append(snippet)
    return supported


def build_research_sight(
    paper: dict[str, Any],
    sections: list[dict[str, Any]],
    baseline_map: BaselineMap,
    direction: str,
    signals: PaperSignals | dict[str, Any] | None = None,
) -> ResearchSight:
    """Generate reading questions, not a second set of paper claims.

    A suggested alternative, generated critique or another paper in the
    baseline map must never establish what this paper actually implemented.
    """
    del baseline_map
    pack = build_paper_evidence_pack(paper, sections, direction)
    sources = append_signal_evidence_snippets(pack, paper, signals)
    pack.grounding_summary = build_grounding_summary(
        pack.evidence_level, pack.confidence, pack.snippets, pack.missing_evidence,
    )
    judgments: list[ResearchSightJudgment] = []

    def review(field: str, needs: tuple[str, ...], question: str, *, proposal: bool = False) -> str:
        missing = [key for key in needs if not sources.get(key)]
        if missing:
            message = f"无法判断：未定位到可核对的 {', '.join(missing)} 片段。"
            judgments.append(ResearchSightJudgment(field, "none", "low", message))
            return message
        references = [ref for key in needs for ref in sources[key]]
        primary = references[0]
        explanation = "建议实验（未执行）" if proposal else "系统推断（待检验）"
        locators = "、".join(ref.id for ref in references)
        judgments.append(ResearchSightJudgment(
            field, primary.id, "low",
            f"{explanation}。依据：{locators}。原文可定位不代表推断成立。",
        ))
        source_label = {
            "metadata.abstract": "摘要",
            "pdf.full_text": "正文",
            "user.supplemental_text": "补充材料（未核验）",
        }[primary.source]
        return f"{explanation}：{question} 依据（{source_label}）：{primary.text}"

    method = "method" if sources.get("method") else "procedure"
    return ResearchSight(
        motivation_sharpness=review(
            "motivation_sharpness", ("task",), "任务定义能否对应论文实际评测的问题？",
        ),
        solution_elegance=review(
            "solution_elegance", (method,), "去掉或替换下述操作后，在相同输入条件下结果是否改变？",
        ),
        evaluation_integrity=review(
            "evaluation_integrity", ("metric", "dataset", "claim"),
            "核对指标定义、样本范围与结果表述；如果评测条件不同，能否仍支持该结论？",
        ),
        paradigm_inspiration=review(
            "paradigm_inspiration", ("contribution", method),
            "比较作者描述的贡献与已有方法，核查两者在相同条件下的实际差异。",
        ),
        why_good=review(
            "why_good", ("claim", "dataset", "metric"),
            "若在相同样本与指标定义下重复观察到该结果，才支持它在这一条件下的稳定性。",
        ),
        why_not_good=review(
            "why_not_good", ("limitation",),
            "确认作者所述限制影响哪些样本，不能直接外推到其他条件。",
        ),
        better_angle=review(
            "better_angle", ("limitation", "claim", "metric"),
            "按下述限制是否出现分组，核查两组是否都符合作者的结果描述。", proposal=True,
        ),
        baseline_comparison=review(
            "baseline_comparison", ("baseline",),
            "先核对原文比较对象是否使用相同数据划分、输入和指标定义，再判断优劣。",
        ),
        next_step_proposal=review(
            "next_step_proposal", ("claim", "dataset", "metric"),
            "固定原评测数据与指标，对照以下结果逐例复核；记录未复现的样本与条件。", proposal=True,
        ),
        evidence_pack=pack,
        critique_evidence=judgments,
    )
