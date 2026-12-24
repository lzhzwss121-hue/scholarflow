"""Conservative local measurement binding for offline evaluation only."""
from __future__ import annotations

import re
from decimal import Decimal
from typing import NamedTuple
from unicodedata import normalize


# Match the entire unit once: '毫秒' is not also '秒', and 'percentage
# points' is not also 'percent'. A suffix takes priority over a metric name.
_UNITS = {
    "percentage_point": r"(?:percent(?:age)?|%)[ _-]?points?|points?|pp|个百分点|百分点",
    "percent": r"%|percent(?:age)?|百分比|百分之",
    "millisecond": r"milliseconds?|msecs?|ms|毫秒",
    "second": r"seconds?|secs?|s|秒",
    "bleu": r"bleu(?:[ -]score)?",
    "db": r"db|decibels?|分贝",
    "f1": r"f1(?: score)?",
    "rouge_l": r"rouge-l",
    "rouge_1": r"rouge-1",
    "rouge_2": r"rouge-2",
    "rouge": r"rouge",
    "accuracy": r"accuracy|准确率",
    "gb": r"gb|gigabytes?",
    "mb": r"mb|megabytes?",
}
_UNIT = re.compile(
    "(?:" + "|".join(f"(?P<{key}>{pattern})" for key, pattern in _UNITS.items()) + r")(?![a-z_])"
)
_NUMBER = re.compile(
    r"(?<![a-z0-9_.+\-])[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d{1,4})?(?!\d|\.\d)"
)
_IDENTIFIER = re.compile(
    r"\b(?:table|fig(?:ure)?\.?|section|method|dataset|model|split|wmt|top|page)\s*$|"
    r"表\s*$|图\s*$|第\s*$"
)
_PREFIX = re.compile(
    r"(?<![a-z0-9])" + _UNIT.pattern + r"\s*(?:is|of|was|equals?|reaches?|scores?|:|=|为|是|达|达到)?\s*$"
)
_SPLIT = re.compile(r"[;；。！？!?\n]|\.(?=\s)|\b(?:whereas|while|but|however)\b|而|但是|但")
_JOIN = re.compile(r"[,，]|\b(?:and|versus|vs)\b|且|以及")
_UNREPORTED = re.compile(
    r"\b(?:not (?:available|measured|reported)|unknown|unreported|unavailable)\b|未报告|未知|不可用"
)
_CORRECTION = re.compile(
    r"\b(?:but|however|instead|rather)\s+(?:actually|in fact|rather|instead|not)\b|"
    r"\b(?:this|that|the) (?:claim|result|value|figure|measurement) (?:is|was) "
    r"(?:false|incorrect|wrong|invalid|retracted|refuted)\b|(?:该|此|上述)(?:结论|数值|结果)(?:不正确|有误|被推翻)"
)
_ANCHOR = re.compile(
    r"(?<![a-z0-9])(?:"
    r"(?:method|dataset|model|baseline|benchmark|metric|split)\s+[a-z0-9][a-z0-9_-]*|"
    r"(?:zero|one|few|multi)[ -]shot|(?:top|x)[ -]?\d+|"
    r"error rate|accuracy|precision|recall|psnr|ssim|lpips|latency|throughput|"
    r"perplexity|auc|iou|mse|mae|rmse|wer|cer|fid|error"
    r")(?![a-z0-9])|错误率|准确率|精确率|召回率|(?:模型|方法|数据集)[甲乙丙丁a-z]"
)
_DIRECTION = {
    "increase": r"\b(?:increas\w*|rais\w*|higher|greater|gain\w*|improv\w*)\b|提升|提高|上升|增加",
    "decrease": r"\b(?:reduc\w*|decreas\w*|lower\w*|degrad\w*|drop\w*)\b|减少|下降|降低",
    "matches": r"\b(?:match(?:es|ed)?|ties?)\b|持平",
    "outperform": r"\b(?:outperform\w*|exceed\w*|better)\b|优于|超过",
    "underperform": r"\b(?:underperform\w*|worse)\b|劣于",
}


class Measurement(NamedTuple):
    value: Decimal
    unit: str


def clean(text: str) -> str:
    value = normalize("NFKC", text).replace("−", "-").casefold()
    return re.sub(r"[ \t]+", " ", value.strip())


def unit_name(text: str) -> str:
    word = clean(text)
    match = _UNIT.fullmatch(word)
    return (match.lastgroup or word) if match else word


def measurements(text: str) -> list[Measurement]:
    text = clean(text)
    facts = []
    for number in _NUMBER.finditer(text):
        before = text[:number.start()]
        after = text[number.end():].lstrip()
        if _IDENTIFIER.search(before) or (before.endswith("[") and after.startswith("]")):
            continue
        suffix = _UNIT.match(after)
        if suffix:
            unit = suffix.lastgroup or ""
        elif re.match(r"[a-z_]", text[number.end():]):
            continue  # Alphanumeric identifier, not a scalar.
        else:
            prefix = _PREFIX.search(before[-60:])
            unit = (prefix.lastgroup or "") if prefix else ""
        facts.append(Measurement(Decimal(number.group()), unit))
    return facts


def fact_clauses(text: str) -> list[str]:
    """Keep qualifiers in 'At 76%, zero-shot ...', but split two readings."""
    clauses = []
    for sentence in _SPLIT.split(clean(text)):
        parts = _JOIN.split(sentence)
        # A second object or predicate can introduce another fact even when
        # the first one has no value ("Model A ... and Model B scores 12%").
        subjects = [reference_terms(part) for part in parts]
        changes_scope = any(
            any(a != b and a.split()[0] == b.split()[0] for a in left for b in right)
            or (left and right and re.search(r"\b(?:unlike|whereas|instead)\b", part))
            for left, right, part in zip(subjects, subjects[1:], parts[1:])
        )
        if changes_scope or sum(bool(measurements(part)) for part in parts) > 1:
            clauses.extend(part.strip() for part in parts if part.strip())
        elif sentence.strip():
            clauses.append(sentence.strip())
    return clauses


def reference_terms(text: str) -> set[str]:
    return {match.group() for match in _ANCHOR.finditer(clean(text))}


def unreported(text: str) -> bool:
    return bool(_UNREPORTED.search(text))


def retracted(text: str) -> bool:
    return bool(_CORRECTION.search(clean(text)))


def relations(text: str) -> set[str]:
    text = clean(text)
    directions = {kind for kind, pattern in _DIRECTION.items() if re.search(pattern, text)}
    if directions & {"increase", "decrease"}:
        if re.search(r"\bto\s+[+\-]?\d|至\s*\d", text):
            directions.add("endpoint")
        if re.search(r"\bby\s+[+\-]?\d", text):
            directions.add("delta")
    return directions


def matches_value(
    fact: Measurement, expected: Decimal, absolute_tolerance: float, relative_tolerance: float,
) -> bool:
    """Use decimal distance, including the boundary, only within the same sign."""
    if not expected.is_finite() or (fact.value < 0) != (expected < 0):
        return False
    absolute = Decimal(str(absolute_tolerance))
    relative = Decimal(str(relative_tolerance))
    if not (absolute.is_finite() and relative.is_finite()):
        return False
    return abs(fact.value - expected) <= max(absolute, abs(expected) * relative)
