"""Offline split isolation. Work identity and question similarity are different:
translations travel together, but do not turn two papers into one work.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from typing import Any, get_args
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from scholarflow_api.gap_identity import paper_aliases
from scholarflow_api.real_paper_facts import clean


_SPLITS = ("train", "dev", "test")
_VERSION_SUFFIX = re.compile(r"[\s./_:@(\[-]+v(?:ersion)?[\s._-]*\d+(?:\.\d+)*$")


def _row(item: Any) -> Mapping[str, Any]:
    return item if isinstance(item, Mapping) else vars(item)


def _canonical_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return ""
        host = parsed.hostname.removeprefix("www.")
    except ValueError:
        return ""
    path = unquote(parsed.path).rstrip("/").removesuffix(".pdf")
    path = _VERSION_SUFFIX.sub("", path)
    # Retain identity-bearing query parameters, e.g. /download?article=42.
    query = sorted((k, v) for k, v in parse_qsl(parsed.query)
                   if not k.startswith("utm_") and k not in {"version", "v", "download"})
    return f"url:{host}{path}?{urlencode(query)}" if path or query else ""


def _work_keys(row: Mapping[str, Any]) -> set[str]:
    # Split isolation is conservative: even a normalized title match blocks
    # cross-split reuse. This is NOT proof of identity for scientific claims.
    keys = set()
    title = clean(row.get("title") or "")
    title = re.sub(r"\b(?:preprint|(?:conference|journal|extended) version)\b", "", title)
    title = _VERSION_SUFFIX.sub("", title.strip(" ()[]"))
    if title := re.sub(r"[\W_]+", "", title):
        keys.add("title:" + title)
    if digest := row.get("source_hash") or row.get("sha256"):
        keys.add("sha256:" + digest.lower())
    # Some frozen cases encode a full arXiv ID in paper_version. A bare
    # edition like 'v2' is NOT a shared identifier across works.
    for version in ("paper_version", "version"):
        keys.update(paper_aliases({"arxiv_id": row.get(version)}))
    for raw in (row["paper_id"], row.get("work_id"), row.get("source_url"),
                row.get("arxiv_id"), row.get("doi"), row.get("openalex_id"),
                *(row.get("aliases") or ())):
        value = clean(raw or "")
        if not value:
            continue
        # Parse prefixed aliases, authority URLs, and bare authority IDs
        # using the same normalization as the decision layer.
        value = re.sub(r"^(arxiv|doi|openalex)-(?=\d|w\d)", r"\1:", value)
        aliases = paper_aliases(dict.fromkeys(("arxiv_id", "doi", "openalex_id"), value))
        if aliases:
            keys.update(_VERSION_SUFFIX.sub("", alias) for alias in aliases)
        elif url := _canonical_url(value):
            keys.add(url)
        elif "://" not in value:
            keys.add("id:" + _VERSION_SUFFIX.sub("", value))
    return keys


def _components(keys: dict[str, set[str]]) -> dict[str, str]:
    by_key = defaultdict(set)
    for paper, aliases in keys.items():
        for alias in aliases:
            by_key[alias].add(paper)
    groups = {}
    for root in sorted(keys):
        pending = [root]
        while pending:
            paper = pending.pop()
            if paper in groups:
                continue
            groups[paper] = root
            for alias in keys[paper]:
                pending.extend(by_key.pop(alias, ()))
    return groups


def work_groups(items: Iterable[Any], resources: Iterable[Any] = ()) -> dict[str, str]:
    """Link all manifest aliases transitively, returning only requested papers."""
    keys = defaultdict(set)
    for row in map(_row, items):
        keys[row["paper_id"]].update(_work_keys(row))
    requested = sorted(keys)
    for row in map(_row, resources):
        keys[row["paper_id"]].update(_work_keys(row))
    components = _components(keys)
    return {paper: components[paper] for paper in requested}


_BILINGUAL = {
    "数据集": "dataset", "模型": "model", "方法": "method", "基线": "baseline", "系统": "system",
    "错误率": "error rate", "准确率": "accuracy", "正确率": "accuracy",
    "精确率": "precision", "召回率": "recall",
    "延迟": "latency", "时延": "latency", "吞吐量": "throughput", "困惑度": "perplexity",
    "局限性": "limitation", "局限": "limitation", "限制": "limitation", "limitations": "limitation",
    "比较": "compare", "对比": "compare", "相比": "compare", "compared": "compare",
    "零样本": "zero shot", "平均": "average", "训练": "training", "测试": "test",
    "甲": "a", "乙": "b", "丙": "c", "丁": "d",
    "采用": "use", "使用": "use", "条件": "conditions", "失效": "fail", "失败": "fail",
    "trained": "training",
}
_FILLERS = re.compile(
    r"论文|报告|结果|表现|分别|如何|哪些|什么|多少|数值|得分|分数|达到|给出|请求|请问|"
    r"[在的是了为上与下有中和该]|"
    r"(?<![a-z0-9])(?:what|how|which|high|much|the|this|paper|do|does|did|is|are|"
    r"was|were|for|on|of|in|with|at|and|as|under|achieve[ds]?|report(?:s|ed)?|results?|"
    r"scores?|values?|performance|given|please)(?![a-z0-9])"
)


def _question_key(question: str) -> str:
    """Lexical bilingual screen, not a general-purpose translation model.

    Ignore interrogative boilerplate but keep named subjects, metric, scale,
    dataset letters and other conditions. Never join by a bare template.
    """
    text = clean(question).replace("×", "x")
    # A named model or dataset often carries an optional type suffix in Chinese.
    text = re.sub(r"([a-z][a-z0-9-]+)\s*(模型|方法|数据集)(?=[在上的中与]|$)", r"\1 ", text)
    text = re.sub(r"表(?=\s*\d)", " table ", text)
    text = re.sub(r"(?<![a-z0-9])(?:x\s*(\d+)|(\d+)\s*x)(?![a-z0-9])",
                  lambda m: " x" + (m[1] or m[2]) + " ", text)
    for source, target in _BILINGUAL.items():
        text = text.replace(source, f" {target} ")
    # Bind names BEFORE removing prepositions and sorting. Model A on Dataset
    # B must not be equivalent to Model B on Dataset A.
    text = re.sub(r"\b(model|dataset|method|system|baseline)\s+([a-z0-9]+)\b",
                  r"\1_\2", text, flags=re.ASCII)
    tokens = re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", _FILLERS.sub(" ", text))
    if len(tokens) < 2:
        return ""
    return " ".join(sorted(tokens))


def _group_keys(rows: list[Mapping[str, Any]], resources: Iterable[Any]) -> dict[str, set[str]]:
    works = work_groups(rows, resources)
    keys = {paper: {"work:" + work} for paper, work in works.items()}
    for row in rows:
        if signature := _question_key(row.get("question") or ""):
            keys[row["paper_id"]].add("question:" + signature)
    return keys


def assign_splits(
    items: Iterable[Any], resources: Iterable[Any] = (), *, seed: str = "real-paper.v1"
) -> dict[str, str]:
    """Deterministic 60/20/20 by connected group for a fixed candidate pool."""
    groups = _components(_group_keys(list(map(_row, items)), resources))
    ordered = sorted(
        set(groups.values()), key=lambda key: hashlib.sha256(f"{seed}:{key}".encode()).digest()
    )
    count = len(ordered)
    # Populate train, then dev, then test; never split a connected group to
    # fill an otherwise empty partition.
    held_out = max(1, round(count / 5))
    dev, test = held_out if count >= 2 else 0, held_out if count >= 3 else 0
    labels = dict(zip(ordered, ["train"] * (count - dev - test) + ["dev"] * dev + ["test"] * test))
    return {paper: labels[key] for paper, key in groups.items()}


def validate_splits(cases: Iterable[Any], resources: Iterable[Any] = ()) -> None:
    rows = list(map(_row, cases))
    works = work_groups(rows, resources)
    seen_works, seen_questions = {}, {}
    for row in rows:
        previous = seen_works.setdefault(works[row["paper_id"]], row)
        if previous["split"] != row["split"]:
            raise ValueError(
                "independent work cannot appear in multiple splits: "
                f"{previous['paper_id']}, {row['paper_id']}"
            )
        if key := _question_key(row["question"]):
            previous = seen_questions.setdefault(key, row)
            if previous["split"] != row["split"]:
                raise ValueError(
                    "cross-split duplicate or near-duplicate question: "
                    f"{previous['case_id']}, {row['case_id']}"
                )


def split_report(cases: Iterable[Any], resources: Iterable[Any] = ()) -> dict[str, Any]:
    """Describe the supplied cohort only; pass validated cases for metric coverage."""
    from scholarflow_api.real_paper_dataset import CaseType

    rows = list(map(_row, cases))
    works = work_groups(rows, resources)

    def describe(group: list[Mapping[str, Any]]) -> dict[str, Any]:
        domains = Counter(row["domain"] for row in group)
        tags = Counter(tag for row in group for tag in set(row["case_types"]))
        languages = Counter(
            "zh" if re.search(r"[\u3400-\u9fff]", row["question"])
            else "en" if re.search("[a-zA-Z]", row["question"]) else "unknown"
            for row in group
        )
        return {
            "case_count": len(group),
            "independent_work_count": len({works[row["paper_id"]] for row in group}),
            "by_domain": dict(sorted(domains.items())),
            "by_case_type": dict(sorted(tags.items())),
            "by_language": dict(sorted(languages.items())),
            "missing_case_types": sorted(set(get_args(CaseType)) - tags.keys()),
            "missing_languages": sorted({"zh", "en"} - languages.keys()),
        }

    return {
        **describe(rows),
        "split_coverage": {
            split: describe([row for row in rows if row["split"] == split])
            for split in _SPLITS
        },
    }
