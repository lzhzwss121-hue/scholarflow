"""Source-only candidate discovery, before any retrieval or system predictions.

The grammar is intentionally narrow. A page of parsed prose is not evidence
that a table, an equation, a figure or another paper version was understood.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from scholarflow_api import real_paper_facts as facts
from scholarflow_api.rag_context import evidence_sentences
from scholarflow_api.rag_index import LocatedTextBlock, normalize_inline_text
from scholarflow_api.real_paper_dataset import _contains_term, normalize_section


_NAME = r"(?!(?:It|We|They|He|She|This|That|These|Those|Our|The|Ours)\b)[A-Z][A-Za-z0-9]{0,40}"
_MODEL = rf"(?P<model>(?:(?:Model|Method|System|Baseline) )?{_NAME})"
_DATA = rf"(?P<data>(?:Dataset |Benchmark )?{_NAME})"
_ZH_MODEL = rf"(?P<model>(?:模型|方法|系统)(?:[甲乙丙丁一二三四]|{_NAME})|{_NAME})"
_ZH_DATA = rf"(?P<data>数据集(?:[甲乙丙丁一二三四]|{_NAME})|{_NAME})"
_METRIC = r"(?P<metric>(?i:error rate|accuracy|precision|recall|latency|PSNR|BLEU|SSIM|F1|AUC|IoU|WER|CER))"
_ZH_METRIC = r"(?P<metric>准确率|正确率|召回率|错误率|精确率|延迟|PSNR|BLEU|SSIM|F1|AUC|IoU)"
_NUMBER = r"(?P<number>[−+-]?\d{1,8}(?:\.\d{1,10})?)"
_VALUE = _NUMBER + r" *(?P<unit>%|％|percent|dB|分贝|ms|milliseconds?|s|seconds?|毫秒|秒|BLEU)"
_VERB = r"(?:reports?|reported|achieves?|achieved|reaches?|reached|obtains?|obtained)"
_MEASUREMENTS = (
    rf"{_MODEL} {_VERB} (?:(?:a|an|the) )?{_METRIC} (?:of |is )?{_VALUE} on {_DATA}",
    rf"{_MODEL} {_VERB} {_VALUE} {_METRIC} on {_DATA}",
    rf"{_MODEL} {_VERB} {_NUMBER} (?P<metric>(?P<unit>BLEU)) on {_DATA}",
    rf"On {_DATA}, {_MODEL} {_VERB} (?:(?:a|an|the) )?{_METRIC} (?:of )?{_VALUE}",
    rf"On {_DATA}, {_MODEL} {_VERB} {_VALUE} {_METRIC}",
    rf"{_ZH_MODEL}在{_ZH_DATA}上(?:的)?{_ZH_METRIC}(?:为|是|达|达到){_VALUE}",
)
_NON_REPORT = (
    rf"{_MODEL} (?:does|did) not (?:report|provide|measure) {_METRIC} (?:on|for) {_DATA}",
    rf"{_METRIC} (?:is|was) not (?:reported|provided|measured) for {_MODEL} on {_DATA}",
    rf"{_ZH_MODEL}(?:未|没有)(?:报告|测量|提供)在{_ZH_DATA}上(?:的)?{_ZH_METRIC}",
    rf"{_ZH_MODEL}在{_ZH_DATA}上(?:未|没有)(?:报告|测量|提供){_ZH_METRIC}",
)
_COMPARISON = (
    rf"{_MODEL} (?:outperforms|outperformed|underperforms|underperformed) "
    rf"{_MODEL.replace('<model>', '<other>')} on {_DATA}",
    rf"{_ZH_MODEL}在{_ZH_DATA}上(?:优于|劣于){_ZH_MODEL.replace('<model>', '<other>')}",
)
_TEXT_FACTS = {
    "body_fact": (
        (rf"{_MODEL} uses [A-Za-z][A-Za-z0-9 -]{{2,75}}", "What does {model} use?"),
        (rf"{_MODEL} (?:is|was) trained on {_DATA}", "What was {model} trained on?"),
        (rf"{_ZH_MODEL}(?:采用|使用)[一-龥A-Za-z0-9]{{2,40}}", "{model}采用了什么？"),
    ),
    "limitation": (
        (rf"{_MODEL} (?:is limited to|only supports|only works on) [A-Za-z][A-Za-z0-9 -]{{2,75}}",
         "What are the limitations of {model}?"),
        (rf"{_ZH_MODEL}仅(?:适用于|支持)[一-龥A-Za-z0-9]{{2,40}}", "{model}有哪些局限？"),
    ),
    "counterexample": (
        (rf"{_MODEL} (?:fails|failed) (?:on|under|with) [A-Za-z][A-Za-z0-9 -]{{2,75}}",
         "Under what conditions does {model} fail?"),
        (rf"{_ZH_MODEL}在[一-龥A-Za-z0-9]{{2,40}}(?:上|下|时)失效", "{model}在什么条件下失效？"),
    ),
}


@dataclass
class _Draft:
    rule: str
    question: str
    tags: list[str]
    expectation: dict
    terms: tuple[str, ...] = ()
    probes: tuple[str, ...] = ()
    trap: str = ""
    number_span: tuple[int, int] | None = None


def _first_match(patterns: tuple[str, ...], text: str) -> re.Match | None:
    for pattern in patterns:
        if match := re.fullmatch(pattern, text):
            return match
    return None


def _metric_draft(match: re.Match, zh: bool) -> _Draft | None:
    model, data, metric = match["model"], match["data"], match["metric"]
    terms = (model, metric, data)
    if len(set(map(facts.clean, terms))) < 3:
        return None
    question = (f"{model}在{data}上的{metric}是多少？" if zh else
                f"What {metric} does {model} report on {data}?")
    if "number" not in match.groupdict():
        probes = ((f"{model}在{data}上的{metric}为", f"{model}在{data}上的{metric}达到") if zh else
                  (f"{model} reports {metric} on {data}", f"{metric} for {model} on {data} is"))
        return _Draft("non_reporting", question, ["no_reliable_hit"],
                      {"comparator": "refusal", "expected_refusal": True}, terms, probes)

    units = {
        "latency": ("millisecond", "second"), "延迟": ("millisecond", "second"),
        "psnr": ("db",), "bleu": ("bleu",),
    }.get(metric.casefold(), ("percent",))
    measured = facts.measurements(match[0])
    if len(measured) != 1 or measured[0].unit not in units:
        return None
    expectation = {
        "comparator": "numeric_with_unit", "expected_value": match["number"],
        "expected_unit": match["unit"], "required_terms": list(terms),
    }
    return _Draft("measurement", question, ["dataset_metric", "numeric_unit_condition"],
                  expectation, terms, number_span=match.span("number"))


def _draft(quote: str, zh: bool) -> _Draft | None:
    source = quote[:-1]
    if match := _first_match(_MEASUREMENTS + _NON_REPORT, source):
        return _metric_draft(match, zh)

    expectation = {"comparator": "normalized_text", "expected_value": quote}
    if match := _first_match(_COMPARISON, source):
        model, other, data = match["model"], match["other"], match["data"]
        if len(set(map(facts.clean, (model, other, data)))) < 3:
            return None
        question = (f"{model}在{data}上与{other}相比表现如何？" if zh else
                    f"How does {model} compare with {other} on {data}?")
        swapped = other + quote[match.end("model"):match.start("other")] + model + quote[match.end("other"):]
        return _Draft("comparison", question, ["comparison"], expectation, (model, other, data), trap=swapped)
    if re.search(r"\b(?:not|never|no|neither|except|unless|if|but|without|instead|incorrect)\b"
                 r"|不|并非|未|没有|但|除非|被推翻|有误|无效", source, re.I):
        return None
    for rule, patterns in _TEXT_FACTS.items():
        for pattern, template in patterns:
            if match := re.fullmatch(pattern, source):
                tags = ["limitation", rule] if rule == "counterexample" else [rule]
                if "data" in match.groupdict():
                    tags.append("experiment_setup")
                return _Draft(rule, template.format(model=match["model"]), tags, expectation)
    return None


_NON_PROSE = re.compile(
    r"\b(?:table|figure|fig|equation|eq|appendix|supplement(?:ary)?|algorithm)\b|"
    r"[表图式]\s*[0-9一二三四五六七八九]|公式|附录|补充材料|[=|∑]", re.I,
)


def _trap(draft: _Draft, quote: str, accepted: list[tuple[LocatedTextBlock, str, _Draft]]) -> str:
    """Only swap comparable observed measurements, never invent a random value."""
    if not draft.number_span:
        return draft.trap
    start, end = draft.number_span
    original = facts.measurements(quote)[0]
    for _, other_quote, other in accepted:
        if not other.number_span or facts.clean(other.terms[1]) != facts.clean(draft.terms[1]):
            continue
        alternate = facts.measurements(other_quote)[0]
        if alternate.unit == original.unit and alternate.value != original.value:
            return quote[:start] + other_quote[slice(*other.number_span)] + quote[end:]
    return ""


def discover_candidates(blocks: list[LocatedTextBlock]) -> tuple[list[dict], dict[str, int]]:
    """Process all parsed pages of one fixed source together; no scoring or I/O."""
    excluded: Counter[str] = Counter()
    proposals: list[tuple[LocatedTextBlock, str, _Draft]] = []
    located = [(block, normalize_inline_text(source))
               for block in blocks for source in evidence_sentences(block.text)]
    sentences = [text for _, text in located]
    for index, (block, quote) in enumerate(located):
        if not block.page or not normalize_section(block.section):
            excluded["unlocated_text"] += 1
        elif block.section in {"abstract", "references", "related_work"}:
            excluded["outside_main_text"] += 1
        elif _NON_PROSE.search(quote):
            excluded["unsupported_structure"] += 1
        elif not quote.endswith((".", "。")) or len(quote) > 240:
            excluded["incomplete_or_long"] += 1
        elif index + 1 < len(sentences) and facts.retracted(sentences[index + 1]):
            excluded["retracted_statement"] += 1
        elif draft := _draft(quote, bool(re.search(r"[一-龥]", quote))):
            proposals.append((block, quote, draft))
        else:
            excluded["no_supported_rule"] += 1

    accepted = []
    questions = Counter(facts.clean(draft.question) for _, _, draft in proposals)
    for block, quote, draft in proposals:
        if questions[facts.clean(draft.question)] > 1:
            excluded["ambiguous_question"] += 1
        elif draft.terms and any(
            text != quote and all(_contains_term(text, term) for term in draft.terms)
            for text in sentences
        ):
            excluded["ambiguous_scope"] += 1
        else:
            accepted.append((block, quote, draft))

    candidates = []
    for block, quote, draft in accepted:
        answerability = "refusal" if draft.probes else "answerable"
        trap = _trap(draft, quote, accepted)
        candidates.append({
            "page": block.page, "normalized_section": normalize_section(block.section),
            "rule": draft.rule, "language": "zh" if "？" in draft.question else "en",
            "question": draft.question, "answerability": answerability,
            "gold_claim": "" if draft.probes else quote, "evidence_excerpt": quote,
            "evidence_type": "main_text", "case_types": [answerability, *draft.tags],
            "answer_expectation": draft.expectation, "refusal_probe_terms": list(draft.probes),
            "contradiction_claims": [trap] if trap and trap not in sentences else [],
        })
    return candidates, dict(sorted(excluded.items()))
