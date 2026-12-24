"""Project-scoped, deterministic projection onto public research terms.

Only constants from this vocabulary can become a search term. Never return
unmatched spans, project descriptions, notes, paths or credentials as a query.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from scholarflow_api.literature import PaperCandidate


SEARCH_SOURCES = ("arxiv", "openalex")


@dataclass
class AgentSearchIntent:
    query: str = ""
    fallback_reason: str = ""
    concepts: list[str] = field(default_factory=list)
    blocked_reason: str = ""
    excluded_concepts: list[str] = field(default_factory=list)
    required_concepts: list[str] = field(default_factory=list)
    min_year: int | None = None
    max_year: int | None = None
    sources: tuple[str, ...] = SEARCH_SOURCES
    exact_query: bool = False


# Order is significant: output the object before the problem and metrics.
# Match the longest alias at each position (VQA is not also generic QA).
_OBJECTS = {
    "image super resolution": ("超分辨率", "图像超分", "超分", "super resolution", "SISR", "SR"),
    "image restoration": ("图像修复", "图像复原", "图像恢复"),
    "image quality assessment": ("图像质量评估", "图像质量评价", "IQA"),
    "image segmentation": ("图像分割", "segmentation"),
    "long document": ("长文档", "长文本", "long context", "long documents"),
    "evidence retrieval": ("证据检索",),
    "evidence RAG": ("证据RAG", "证据 RAG"),
    "RAG": ("检索增强生成", "retrieval augmented generation"),
    "retrieval question answering": ("检索问答", "retrieval QA", "retrieval based question answering"),
    "visual question answering": ("视觉问答", "VQA"),
    "question answering": ("问答", "QA"),
    "vision language model": ("视觉语言模型", "VLM", "VLMs", "LVLM", "vision language models", "vision language"),
    "multimodal": ("多模态", "多模态大模型", "MLLM", "MLLMs"),
    "large language model": ("大语言模型", "大模型", "LLM", "LLMs", "large language models"),
    "research agent": ("科研智能体", "智能体", "tool augmented agent", "research agents"),
    "sparse autoencoder": ("稀疏自编码器", "SAE"),
    "diffusion model": ("扩散模型", "diffusion models", "diffusion"),
    "state space model": ("状态空间模型", "SSM", "state space models"),
    "transformer": ("transformers",),
}
# Maintain the public projection at the topic level. A proposed query may
# reuse these identifiers, never introduce arbitrary method or dataset names.
METHODS = ("SwinIR", "EDSR", "RCAN", "MambaIR", "MambaIRv2", "HAT", "ESRGAN", "SRCNN", "LLaVA")
DATASETS = ("Set5", "Set14", "DIV2K", "Urban100", "Manga109", "BSD100", "COCO", "POPE")
SCALES = tuple(f"x{i}" for i in (2, 3, 4, 8))
CONDITIONS = frozenset((*METHODS, *DATASETS, *SCALES))
_TOPICS = {
    **_OBJECTS,
    "object hallucination": ("物体幻觉", "对象幻觉", "目标幻觉", "object hallucinations"),
    "hallucination": ("幻觉", "hallucinations", "hallucinated"),
    "evidence faithfulness": ("证据忠实性", "忠实性", "faithfulness", "faithful"),
    "visual grounding": ("视觉定位", "视觉指代"),
    "refusal rate": ("拒答率", "拒答", "abstention rate", "abstention", "refusal"),
    "mechanistic interpretability": ("机制可解释性",),
    "uncertainty calibration": ("不确定性校准",),
    "robustness": ("鲁棒性",),
    "medical": ("医学", "医疗", "clinical"),
    "OCR": ("文字识别", "光学字符识别"),
    **{term: () for term in (*METHODS, *DATASETS)},
    **{scale: () for scale in SCALES},
    "CHAIR": ("CHAIRs", "CHAIRi"), "COCO": ("MSCOCO",),
    "PSNR": ("峰值信噪比",), "SSIM": ("结构相似性",), "LPIPS": (),
    "recall": ("召回率",), "precision": ("精确率", "查准率"), "accuracy": ("准确率",),
    "evaluation": ("评估", "评价", "评测", "测评", "评估方法", "evaluating", "evaluate", "evaluations"),
    "benchmark": ("基准测试", "基准", "benchmarks"),
    "survey": ("综述", "surveys"),
}
_MODIFIERS = {"evaluation", "benchmark", "survey"}
_ALIASES = {alias.lower(): key for key, aliases in _TOPICS.items() for alias in (key, *aliases)}
_PATTERN = re.compile("|".join(
    r"(?<![a-z0-9])" + re.escape(alias).replace(r"\ ", r"[\s-]+") + r"(?![a-z0-9])"
    if alias.isascii() else re.escape(alias)
    for alias in sorted(_ALIASES, key=len, reverse=True)
), re.I)
_PRIVATE = re.compile(
    r"笔记|备注|私有|私人|密钥|密码|凭证|令牌|保密|(?:private|personal|internal|confidential)(?![a-z0-9])|"
    r"(?<![a-z0-9])(?:notes?|memo|token|api[_ -]?key|secret|password|authorization|bearer|credential)(?![a-z0-9])|"
    r"(?<![a-z0-9])(?:sk|gh[pousr]|github_pat)[-_]|https?://|[/\\]|@|<[^>]*>|\$\{|\{\{|"
    r"\[(?:redacted|secret|private|placeholder|token|credential)|"
    r"\S+\.(?:pdf|txt|md|json)(?![a-z0-9])", re.I,
)
_EXCLUDED = re.compile(
    r"排除|不含|不要(?:使用|采用|考虑|涉及|包括)?|不使用|不用|不包括|不包含|不考虑|不涉及|避免|而非|(?:^|\s)非\s*|"
    r"\b(?:exclude|excluding|avoid|without|not|except|ignore)\b", re.I,
)
_REQUIRED = re.compile(r"必须|务必|仅限|只看|只用|仅含|限定|要求(?:覆盖|包含)|\b(?:must|only|required|require)\b", re.I)
_FORMAT = re.compile(
    r"(?:必须|务必)?(?:可定位|可追溯)(?:原文)?证据|"
    r"(?:必须)?(?:只|仅|不要)?(?:返回|输出|列出|总结|概括|用表格|以表格|用中文|用英文|按表格)|"
    r"\b(?:only|must)\s+(?:return|respond|output|list|summari[sz]e|answer)\b", re.I,
)
_GENERIC = re.compile(
    r"\b(?:a|the|and|find|evidence|for|retrieval|search|papers?|literature|research|workflow|"
    r"run|this|review|project|current|related|please|"
    r"execute|once|continue|survey|in|table|as|markdown|json|format|local|bounded|fallback)\b|"
    r"请|根据|我的|本|当前|项目|方向|继续|研究|检索|查找|搜索|精读|相关|文献|论文|对比|已有|方法|的|局限|"
    r"提出|一个|可以|验证|问题|回答|中文|英文|证据|格式|表格|并|按|用|只|仅|以|列出|可定位|总结|不要|执行|任务|报告|生成",
    re.I,
)
_CONTROL = re.compile(
    r"\b(?:and|then)\s+(?:halt|stop|finish|report|respond)\b.*$|"
    r"^(?:test|review|list|summarize)\s+(?:[a-z]+ed\s+)?(?:topics|directions|results)\b",
    re.I,
)


_SCALE = re.compile(
    r"(?<![a-z0-9.])(?:(?:x|×|scale)\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*(?:x|×|倍))(?![a-z0-9])", re.I,
)
_ATTACHED_SCALE = re.compile(r"(?<![a-z0-9])(" + "|".join(DATASETS + METHODS) + r")(?=[x×]\s*\d)", re.I)


def normalize_scales(text: str) -> str:
    text = re.sub(r"(?i)(?<![a-z0-9])Set\s+(5|14)(?![0-9])", r"Set\1", text)
    text = _ATTACHED_SCALE.sub(r"\1 ", text)
    return _SCALE.sub(lambda m: "x" + (m[1] or m[2]), text)


def unknown_measurement_identity(text: str) -> bool:
    """Detect unresolved method/dataset-like names; never forward those tokens."""
    residual = _GENERIC.sub("", _PATTERN.sub("", text))
    for name in re.findall(r"[A-Za-z][A-Za-z0-9_-]+", residual):
        if name.lower() not in {"db", "pdf"} and (
            re.search(r"[A-Z0-9]", name[1:]) or name.lower().endswith(("net", "gan"))
        ):
            return True
    return False


def _concepts(text: str) -> set[str]:
    text = normalize_scales(text)
    hits = {_ALIASES[re.sub(r"[\s-]+", " ", m[0].lower())] for m in _PATTERN.finditer(text)}
    if "object hallucination" in hits:
        hits.discard("hallucination")
    return hits


def _ordered(hits: set[str]) -> list[str]:
    return [term for term in _TOPICS if term in hits]


def object_alias_groups(text: str) -> dict[str, list[str]]:
    """Object groups for the literature scorer, including topics with only metric modifiers."""
    hits = _concepts(text)
    return {name.replace(" ", "_").lower(): [name, *aliases]
            for name, aliases in _OBJECTS.items() if name in hits}


def _public_part(text: str) -> tuple[str, bool]:
    text = unicodedata.normalize("NFKC", text)
    # A short list of recognized metrics is not a filesystem path.
    text = re.sub(r"(?i)(?<![a-z0-9_/])(?:PSNR|SSIM|LPIPS)(?:/(?:PSNR|SSIM|LPIPS))+(?![a-z0-9/_.])",
                  lambda m: m[0].replace("/", " "), text)
    private = _PRIVATE.search(text)
    return (text[:private.start()], True) if private else (text, False)


_SOURCE_NAME = r"(?<![a-z0-9])(?:arxiv|openalex)(?![a-z0-9])"
_SOURCE = re.compile(
    r"(?:(?P<exclude>排除|过滤|避免|无|(?:禁止|勿|不要|不)(?:使用|用|含|从|包括|涉及|在)?|"
    r"\b(?:excluding|exclude|without|avoid|not(?:\s+(?:from|use))?)\b)"
    r"|仅限|仅使用|只使用|限定|只看|只用|仅从|只从|从|来源[为:：]?|\bsources?:|\bonly(?:\s+from)?\b)?"
    rf"[ \t]{{0,8}}(?P<names>{_SOURCE_NAME}(?:\s*(?:和|与|或|、|and|or)\s*{_SOURCE_NAME})?)(?:\s+only\b)?",
    re.I,
)


def _source_scope(text: str) -> tuple[str, tuple[str, ...]]:
    selected, excluded = set(), set()

    def consume(match: re.Match) -> str:
        # The source can also be the last item in a mixed exclusion list.
        prefix = re.split(r"[,;。！？!?\n]", text[:match.start()])[-1]
        negative = match["exclude"] or _EXCLUDED.search(prefix)
        group = excluded if negative else selected
        group.update(re.findall(_SOURCE_NAME, match["names"].lower()))
        # "exclude arXiv and LPIPS" excludes both a source and a concept.
        if match["exclude"] and re.match(r"\s*(?:和|与|或|、|and|or)", text[match.end():], re.I):
            return " 排除 "
        return " "

    text = _SOURCE.sub(consume, text)
    if selected & excluded or re.search(r"(?:来源|sources?)\s*[:：]\s*\w", text, re.I):
        return text, ()
    sources = tuple(s for s in SEARCH_SOURCES if s in (selected or SEARCH_SOURCES) and s not in excluded)
    return text, sources


def _year_bounds(text: str) -> tuple[str, int | None, int | None]:
    # The year is an eligibility check on metadata, not a search token.
    years = re.findall(r"(?<![a-z0-9])(?:19|20)\d{2}(?![a-z0-9])", text, re.I)
    recent = re.search(r"(?:最近|过去|近)\s*([一二两三四五六七八九十]|\d{1,2})\s*年|"
                       r"\b(?:last|past)\s+(\d{1,2})\s+years?\b", text, re.I)
    if recent:
        value = recent[1] or recent[2]
        count = int(value) if value.isdigit() else "零一二三四五六七八九十".index(value.replace("两", "二"))
        if years or count < 1:
            return "", 1, 0
        now = datetime.now(timezone.utc).year
        return text.replace(recent[0], ""), now - count + 1, now
    if not years:
        return text, None, None
    year = int(years[0])
    low, high = year, year
    if len(years) == 2 and re.search(rf"{year}\s*年?\s*(?:[-–—~]|至|到|to)\s*{years[1]}", text):
        high = int(years[1])
    elif len(years) != 1:
        return "", 1, 0
    elif re.search(rf"since\s+{year}|{year}\s*年?\s*(?:以来|及以后)", text, re.I):
        high = None
    elif re.search(rf"after\s+{year}|{year}\s*年?\s*(?:之后|以后|后)", text, re.I):
        low, high = year + 1, None
    elif re.search(rf"before\s+{year}|{year}\s*年?\s*(?:之前|以前|前)", text, re.I):
        low, high = None, year - 1
    text = re.sub(r"(?:限定|限于|仅限|只看|仅看|only)\s*(?=(?:19|20)\d{2})", "", text, flags=re.I)
    return text, low, high


def _extract(text: str) -> tuple[set[str], set[str], set[str], bool]:
    positive, required, excluded = set(), set(), set()
    text = _CONTROL.sub("", _FORMAT.sub(" ", text))
    for clause in re.split(r"[,;。！？!?\n]", text):
        parts = _EXCLUDED.split(clause, maxsplit=1)
        positive.update(_concepts(parts[0]))
        if len(parts) == 2:
            terms = _concepts(parts[1])
            if not terms:
                return set(), set(), set(), True
            excluded.update(terms)
        if match := _REQUIRED.search(parts[0]):
            terms = _concepts(parts[0][match.end():])
            if not terms:
                return set(), set(), set(), True
            required.update(terms)
    has_specific_text = bool(re.search(r"\w", _GENERIC.sub("", _PATTERN.sub("", text))))
    return positive, required, excluded, has_specific_text


def build_agent_search_intent(task: str, project: dict) -> AgentSearchIntent:
    text, sensitive = _public_part(task)
    text, sources = _source_scope(text)
    if not sources:
        return AgentSearchIntent(blocked_reason="检索来源冲突，请明确可用的文献来源。", sources=())
    text = normalize_scales(text)
    if any(m[0].lower() not in SCALES for m in _SCALE.finditer(text)):
        return AgentSearchIntent(blocked_reason="未识别的研究倍率，请明确提供可用条件。")
    text, low, high = _year_bounds(text)
    positive, required, excluded, specific = _extract(text)
    blocked = AgentSearchIntent(blocked_reason="无法安全识别检索主题，请明确提供公开的研究对象及指标。")
    # Dropping an unknown identifier from a measurement question could
    # silently ascribe a competing method's numbers to the requested method.
    if positive & {"PSNR", "SSIM", "LPIPS"} and unknown_measurement_identity(text):
        return blocked
    if low is not None and high is not None and low > high:
        return AgentSearchIntent(blocked_reason="年份范围无效，请明确给出起止年份。")
    if _matches(" ".join(_ordered(positive))) & excluded:
        return AgentSearchIntent(blocked_reason="检索主题或必要条件与排除项冲突，请明确研究对象。")
    fallback = ""
    if not (positive - _MODIFIERS):
        if sensitive or specific:
            return blocked
        for key, label in (("keyword", "关键词"), ("field", "领域"), ("title", "标题")):
            project_text, _ = _public_part(str(project.get(key) or "")[:500])
            project_terms, _, project_excluded, _ = _extract(project_text)
            if project_terms - _MODIFIERS:
                positive.update(project_terms)
                excluded.update(project_excluded)
                fallback = f"当前任务未明确研究对象，使用项目{label}中可识别的公开主题。"
                break
    if not (positive - _MODIFIERS) or positive & excluded:
        return blocked
    concepts = _ordered(positive)
    result = AgentSearchIntent(
        query=" ".join(concepts), concepts=concepts, required_concepts=_ordered(required),
        excluded_concepts=_ordered(excluded), fallback_reason=fallback,
        min_year=low, max_year=high,
        sources=sources,
    )
    if not allows_query(result, result.query):
        return AgentSearchIntent(blocked_reason="主题或约束过多，请缩短公开研究主题并明确必要条件。")
    return result


def _matches(text: str) -> set[str]:
    hits = _concepts(text)
    if "object hallucination" in hits:
        hits.add("hallucination")
    if "retrieval question answering" in hits:
        hits.add("question answering")
    if "RAG" in hits:
        hits.add("evidence RAG")
    if "evidence RAG" in hits:
        hits.add("RAG")
    return hits


_SEARCH_MODIFIERS = re.compile(r"\b(?:single|blind|large|dataset|method|workflow|model|evaluation)\b", re.I)


def allows_query(intent: AgentSearchIntent, query: str) -> bool:
    """Keep expansions tied to this object and reject excluded/cross-domain aliases."""
    if not intent.query or intent.blocked_reason or len(query.split()) > 8:
        return False
    if intent.exact_query and query != intent.query:
        return False
    if _SEARCH_MODIFIERS.sub("", _PATTERN.sub("", query)).strip():
        return False
    hits = _matches(query)
    requested = set(intent.concepts)
    anchors = requested & _OBJECTS.keys()
    if not (anchors or requested - _MODIFIERS).intersection(hits) or hits.intersection(intent.excluded_concepts):
        return False
    if not (set(intent.required_concepts) | (requested & CONDITIONS)).issubset(hits):
        return False
    allowed = _matches(intent.query) | _MODIFIERS
    if requested & {"vision language model", "multimodal", "visual question answering", "object hallucination"}:
        allowed.update({"vision language model", "multimodal", "object hallucination", "hallucination",
                        "visual grounding", "POPE", "evidence faithfulness"})
    return hits.issubset(allowed)


def _paper_text(paper: PaperCandidate | dict) -> str:
    data = paper if isinstance(paper, dict) else vars(paper)
    return " ".join(str(data.get(key) or "") for key in ("title", "abstract", "type"))


_Paper = TypeVar("_Paper", bound="PaperCandidate | dict")


def filter_agent_candidates(intent: AgentSearchIntent, papers: list[_Paper]) -> list[_Paper]:
    if not intent.query or intent.blocked_reason:
        return []
    required = set(intent.required_concepts)
    # Competing fields can share a problem name or metric (e.g. hallucination).
    required.update(set(intent.concepts) & _OBJECTS.keys())
    required.update(set(intent.concepts) & CONDITIONS)
    result = []
    for paper in papers:
        if intent.min_year is not None or intent.max_year is not None:
            year = paper.get("year") if isinstance(paper, dict) else paper.year
            if not re.fullmatch(r"\d{4}", str(year)):
                continue
            if not (intent.min_year or 0) <= int(year) <= (intent.max_year or 9999):
                continue
        hits = _matches(_paper_text(paper))
        if not hits.intersection(intent.excluded_concepts) and required.issubset(hits):
            result.append(paper)
    return result


def search_concept_coverage(
    intent: AgentSearchIntent, papers: Iterable[PaperCandidate | dict],
) -> tuple[list[str], list[str]]:
    """Metadata coverage is not evidence verification; do not match generated relation text."""
    hits: set[str] = set()
    for paper in papers:
        hits.update(_matches(_paper_text(paper)))
    return [c for c in intent.concepts if c in hits], [c for c in intent.concepts if c not in hits]
