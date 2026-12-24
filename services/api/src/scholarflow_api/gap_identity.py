"""Conservative record-to-work projection for the research decision layer.

Only explicit authority IDs link records. A title fingerprint (including
rag_index's title: key) can flag a possible missing bridge, never create one.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlsplit


_ARXIV = re.compile(r"([a-z-]+(?:\.[a-z-]+)?/\d{7}|\d{4}\.\d{4,5})(v[1-9]\d*)?", re.I)
_DOI = re.compile(r"10\.\d{4,9}/[-._;()/:a-z0-9]+", re.I)
_OPENALEX = re.compile(r"W[1-9]\d{3,}", re.I)


def _identifiers(paper: dict[str, Any]) -> tuple[set[str], set[str]]:
    aliases, versions = set(), set()
    for name in ("doi", "arxiv_id", "openalex_id", "canonical_work_id", "url", "pdf_url"):
        value = str(paper.get(name) or "").strip().lower()
        if not value:
            continue
        kind = name.removesuffix("_id")
        if value.startswith(("http://", "https://")):
            try:
                url = urlsplit(value)
            except ValueError:
                continue
            host = (url.hostname or "").removeprefix("www.")
            value = unquote(url.path).strip("/")
            if host in {"doi.org", "dx.doi.org"}:
                kind = "doi"
            elif host in {"arxiv.org", "export.arxiv.org"} and value.startswith(("abs/", "pdf/")):
                kind, value = "arxiv", value.partition("/")[2].removesuffix(".pdf")
            elif host in {"openalex.org", "api.openalex.org"}:
                kind, value = "openalex", value.removeprefix("works/")
            else:
                continue
        elif value.startswith(("doi:", "arxiv:", "openalex:")):
            kind, _, value = value.partition(":")
            value = value.strip()
        if kind == "doi" and value.startswith("10.48550/arxiv."):
            kind, value = "arxiv", value.removeprefix("10.48550/arxiv.")
        if kind == "doi" and _DOI.fullmatch(value):
            aliases.add(f"doi:{value}")
        elif kind == "openalex" and _OPENALEX.fullmatch(value):
            aliases.add(f"openalex:{value.upper()}")
        elif kind == "arxiv" and (match := _ARXIV.fullmatch(value)):
            aliases.add(f"arxiv:{match[1]}")
            if match[2]:
                versions.add(match[2])
    return aliases, versions


def paper_aliases(paper: dict[str, Any]) -> set[str]:
    return _identifiers(paper)[0]


def paper_version(paper: dict[str, Any]) -> str:
    for field in ("paper_version", "source_version", "version"):
        if value := str(paper.get(field) or "").strip():
            return value
    return ", ".join(sorted(_identifiers(paper)[1]))


def source_record_key(paper: dict[str, Any]) -> str:
    """Repeated retrieval of a source edition, not a vote for independence."""
    aliases = sorted(paper_aliases(paper))
    # Missing identifiers cannot justify overwriting a different source record.
    fallback = [] if aliases else [
        str(paper.get(key) or "").strip().casefold()
        for key in ("url", "authors", "year", "abstract")
    ]
    return json.dumps([
        str(paper.get("source") or "").casefold(),
        str(paper.get("title") or "").strip().casefold(),
        aliases, paper_version(paper), fallback,
    ], ensure_ascii=False)


@dataclass(frozen=True)
class GapWork:
    work_id: str
    aliases: tuple[str, ...]
    status: str
    warning: str = ""


def resolve_gap_works(papers: list[dict[str, Any]]) -> dict[str, GapWork]:
    """Resolve connected components across *all* project metadata before filtering."""
    by_record: dict[str, set[str]] = defaultdict(set)
    by_alias: dict[str, set[str]] = defaultdict(set)
    weak_matches: dict[str, set[str]] = defaultdict(set)
    for paper in papers:
        record = str(paper.get("paper_id") or paper.get("id") or "").strip()
        if not record:
            continue
        aliases = paper_aliases(paper)
        by_record[record].update(aliases)
        for alias in aliases:
            by_alias[alias].add(record)
        title = str(paper.get("title") or "").casefold()
        title = re.sub(r"\b(preprint|conference version|journal version|extended version)\b", "", title)
        if title := re.sub(r"[\W_]+", "", title):
            weak_matches[f"name:{title}"].add(record)
        canonical = str(paper.get("canonical_work_id") or "").strip().casefold()
        if canonical.startswith("title:") and canonical[6:]:
            weak_matches[canonical].add(record)
        if excerpt := str(paper.get("snippet") or "").strip().casefold():
            weak_matches[f"quote:{excerpt}"].add(record)

    resolved: dict[str, GapWork] = {}
    for record in by_record:
        if record in resolved:
            continue
        pending, component, aliases = [record], set(), set()
        while pending:
            node = pending.pop()
            if node in component:
                continue
            component.add(node)
            for alias in by_record[node] - aliases:
                aliases.add(alias)
                pending.extend(by_alias[alias])
        keys = tuple(sorted(aliases))
        if not keys:
            work = GapWork("", (), "unknown", f"{record}：缺少可信 DOI、arXiv 或 OpenAlex 标识，标题不能证明独立性。")
        elif len({a.partition(":")[0] for a in keys}) < len(keys):
            work = GapWork("", keys, "conflicted", f"作品标识冲突：{', '.join(keys)}，不计为独立佐证。")
        else:
            primary = next((key for key in keys if key.startswith("doi:")), keys[0])
            work = GapWork(primary, keys, "verified")
        for node in component:
            resolved[node] = work

    # A shared title/quotation across disjoint namespaces may be a missing crosswalk.
    # Quarantine both sides, including their alternate records. Two distinct
    # DOIs, for example, are not conflated solely because titles match.
    ambiguous: set[str] = set()
    for records in weak_matches.values():
        if len(records) < 2:
            continue
        works = {resolved[r] for r in records if resolved[r].work_id}
        namespaces = {work: {a.partition(":")[0] for a in work.aliases} for work in works}
        for left in works:
            if any(namespaces[left].isdisjoint(namespaces[right]) for right in works):
                ambiguous.add(left.work_id)
    for record, work in resolved.items():
        if work.work_id in ambiguous:
            resolved[record] = GapWork(
                work.work_id, work.aliases, "ambiguous",
                f"{work.work_id}：同名或同一摘录的记录缺少跨来源标识映射，暂不计入独立佐证。",
            )
    return resolved
