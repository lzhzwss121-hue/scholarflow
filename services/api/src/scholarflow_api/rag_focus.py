"""Check the words actually published, separately from chunk retrieval.

These are conservative lexical checks, not a semantic judge or a reference
answer. Numeric questions require a measurement in the same sentence as the
requested metric, subject and condition. Other questions allow partial coverage.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from scholarflow_api.rag_retrieval import matched_retrieval_anchors, retrieval_anchor_terms

_QUERY_WORDS = frozenset("""
does did was are were for and how why where when can could should would what whether
address describe show reported report reports give provide supports find original
page value number much many compared respectively please tell explain achieve achieves proposed
的 是 多少 是多少 什么 是什么 结果是什么 上的 为多少 分别为多少 分别是多少 对比 比较 哪些 有哪些 的数值 数值
""".split())
_METRIC = re.compile(
    r"(?<![a-z0-9])(?:psnr|ssim|lpips|bleu|f1|auc|iou|map|recall|precision|accuracy|"
    r"error rate|latency|perplexity|wer|cer|mse|rmse|mae|fid|top[- ]?\d+ accuracy|score)"
    r"(?![a-z0-9])|准确率|召回率|正确率|错误率|精确率|延迟|得分",
    re.I,
)
_QUANTITY = re.compile(
    r"多少|数值|几分|多大|多高|几倍|百分之几|\b(?:how (?:much|many|high)|numeric|value|percentage)\b",
    re.I,
)
_VALUE = re.compile(
    r"(?<![a-z0-9_.])(?P<number>[+−-]?(?:\d+(?:\.\d+)?|\.\d+))"
    r"\s*(?P<unit>%|percentage points?|percent|dB|ms|s|seconds?|倍|秒|分)?"
    r"(?![a-z0-9]|\.\d|\s*(?:images?|samples?|epochs?|gpus?|张|个)\b)", re.I
)
_LINK = re.compile(
    r"\s*(?:is|of|was|equals?|reaches?|achieves?|scores?|:|：|=|为|是|达到|达|约|为约)?\s*",
    re.I,
)
# Explicit scale and named A/B conditions are not included by the retriever's
# three-character minimum. Treat them as restrictions, never as measurements.
_CONDITION = re.compile(r"(?<![a-z0-9])(?:[x×]\s*\d+|\d+\s*[x×]|(?:dataset|model|method|split)\s+[a-z])(?![a-z0-9])", re.I)
_BASELINE = re.compile(r"\bbaselines?\b|compared (?:with|to)|versus|\bvs\b\.?|control group|对照|相比|基线", re.I)
_NO_VALUE = re.compile(r"\b(?:not (?:available|reported|measured)|unknown|unreported|no measurements?)\b|未报告|未提供|未测量|未知", re.I)


def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text.casefold().replace("×", "x")).strip()
    return re.sub(r"(?<![a-z0-9])(?:x\s*(\d+)|(\d+)\s*x)(?![a-z0-9])",
                  lambda m: "x" + (m[1] or m[2]), text)


def _measurements(text: str, metric: str, required: set[str]) -> set[str]:
    """Bind a value locally; never use the digit in a dataset name or scale."""
    facts = set()
    for clause in re.split(r"[;；。！？!?]|\.(?=\s)|[,，]\s*(?:and|but|while|whereas|而|但)", text):
        if _NO_VALUE.search(clause) or required.difference(matched_retrieval_anchors(list(required), clause)):
            continue
        clean = _CONDITION.sub(" ", clause)
        markers = list(_METRIC.finditer(clean))
        if not markers and not _METRIC.fullmatch(metric):
            markers = list(re.finditer(r"(?<![a-z0-9])" + re.escape(metric) + r"(?![a-z0-9])", clean, re.I))
        for index, marker in enumerate(markers):
            if marker.group().casefold() != metric:
                continue
            right = markers[index+1].start() if index+1 < len(markers) else len(clean)
            after = clean[marker.end():right]
            value = _VALUE.match(after, _LINK.match(after).end())
            if not value and index == 0:
                # Also accept "32.4 dB PSNR", but not an unrelated earlier number.
                value = next((m for m in _VALUE.finditer(clean[:marker.start()])
                              if not clean[m.end():marker.start()].strip()), None)
            if value:
                number = Decimal(value["number"].replace("−", "-"))
                unit = value["unit"] or ""
                if unit == "percent":
                    unit = "%"
                facts.add(f"{number.normalize()}{unit}")
    return facts


@dataclass(frozen=True)
class SentenceMatch:
    matched: frozenset[str]
    measurements: tuple[tuple[str, str], ...]
    relevant: bool


@dataclass(frozen=True)
class QuestionFocus:
    anchors: tuple[str, ...]
    entities: frozenset[str]
    conditions: tuple[str, ...]
    metrics: tuple[str, ...]
    numeric: bool
    baseline: bool

    @classmethod
    def parse(cls, question: str) -> QuestionFocus:
        query = _clean(question)
        segmented = re.sub(r"是否|能否|吗(?=[？?]|$)|可否", " ", question)
        segmented = re.sub(r"(提高|提升|降低|减少|改善|优于)", r" \1 ", segmented)
        anchors = [a for a in retrieval_anchor_terms(segmented) if a not in _QUERY_WORDS]
        conditions = tuple(dict.fromkeys(m.group() for m in _CONDITION.finditer(query)))
        metrics = tuple(dict.fromkeys(m.group() for m in _METRIC.finditer(query)))
        definition = re.search(r"\b(?:definition|meaning|limitations?|purpose|role|means?)\b", query)
        bare_metric = re.fullmatch(r"what is (?:the )?(" + _METRIC.pattern + r")\??", query, re.I)
        numeric = bool(_QUANTITY.search(query) or (
            metrics and re.search(r"\bwhat\b", query) and not (definition or bare_metric)
        ))
        if numeric and not metrics:
            # Unknown scientific symbols need the same value requirement.
            metrics = tuple(dict.fromkeys(a.casefold() for a in re.findall(r"\b[A-Z]{2,}\d*\b", question)))
        if "baseline" in anchors and "baselines" in anchors:
            anchors.remove("baselines")
        # Preserve named methods and datasets even when another method on the
        # same dataset reports exactly the requested metric.
        names = {word.casefold() for word in re.findall(r"[a-zA-Z][a-zA-Z0-9]+", question)
                 if any(c.isupper() or c.isdigit() for c in word)}
        entities = (names & set(anchors)) - set(" ".join(metrics + conditions).split())
        entities.update(a for a in anchors if re.fullmatch(r"(?:模型|方法|方案|数据集)[甲乙丙丁一二三四]", a))
        return cls(tuple(dict.fromkeys(anchors)), frozenset(entities), conditions, metrics,
                   numeric, bool(_BASELINE.search(query)))

    @property
    def aspects(self) -> set[str]:
        return set(self.anchors) | set(self.conditions) | set(self.metrics) | (
            {f"{term} 数值" for term in self.metrics or ("所问",)} if self.numeric else set()
        )

    def match(self, sentence: str) -> SentenceMatch:
        text = _clean(sentence)
        matched = set(matched_retrieval_anchors(list(self.anchors + self.metrics + self.conditions), text))
        for verb in {"improve", "reduce", "increase", "decrease"} & set(self.anchors):
            if re.search(rf"\b{verb}(?:s|d)\b", text):
                matched.add(verb)
        if self.baseline and _BASELINE.search(text):
            matched.update(set(self.anchors) & {"baseline", "baselines"})
        if any(term not in matched for term in self.conditions):
            return SentenceMatch(frozenset(matched), (), False)
        if self.baseline and not _BASELINE.search(text):
            return SentenceMatch(frozenset(matched), (), False)

        facts: list[tuple[str, str]] = []
        metric_terms = set(" ".join(self.metrics + self.conditions).split())
        subjects = set(self.anchors) - metric_terms - {"baseline", "baselines"}
        identifiers = set(self.entities) | {a for a in subjects if re.search(r"[a-z]\d", a)}
        required = identifiers | set(self.conditions)
        if self.numeric and subjects and not identifiers and not required:
            required = subjects
        for metric in self.metrics:
            if metric in matched:
                facts.extend((metric, v) for v in sorted(_measurements(text, metric, required)))
        if self.numeric:
            if self.metrics:
                matched.update(f"{term} 数值" for term, _ in facts)
            elif _VALUE.search(_CONDITION.sub(" ", text)) and not _NO_VALUE.search(text):
                matched.add("所问 数值")
            # A matching metric from a different dataset is not a partial answer.
            if not any(a.endswith(" 数值") for a in matched) or not required <= matched:
                return SentenceMatch(frozenset(matched), (), False)
        elif self.metrics and (not matched.intersection(self.metrics) or not identifiers <= matched):
            return SentenceMatch(frozenset(matched), (), False)
        topic = set(self.anchors) - {"baseline", "baselines"}
        relevant = bool(matched) and (not topic or bool(matched & topic))
        return SentenceMatch(frozenset(matched), tuple(facts), relevant)
