"""Sentence boundaries shared by extractive answers and citation verification."""

from __future__ import annotations

import re
from collections.abc import Iterator


_SECTION_LINE = re.compile(
    r"^[ \t]*(?:\d+(?:\.\d+)*\.?[ \t]+)?"
    r"(?:abstract|introduction|background|methods?|experiments?|results?|discussion|"
    r"limitations?|conclusions?|摘要|实验结果|结论|讨论|\[Section: [a-z_]+\]|\[PDF page \d+\])"
    r"[ \t]*:?[ \t]*\r?\n",
    re.IGNORECASE | re.MULTILINE,
)
_SENTENCE_END = re.compile(r"""[。！？!?]+[”’」』"']*|\.[”’"']*(?=\s|$)""")
_ABBREVIATION = re.compile(
    r"\b(?:et al|e\.g|i\.e|vs|cf|figs?|eqs?|ref|dr|prof|no)\.$",
    re.IGNORECASE,
)
_INTRODUCES_QUOTE = re.compile(
    r"\b(?:claim(?:ed|s)?|report(?:ed|s)?|argued|stated|suggested|found|showed)\s+"
    r"(?:the following|this)\.$|(?:声称|报告|指出|认为|发现)(?:如下|以下结论)。$",
    re.IGNORECASE,
)
_QUALIFIES_PREVIOUS = re.compile(
    r"^(?:(?:however|but|in fact)[, ]+)?"
    r"(?:(?:this|these|the|that|such)\s+(?:result|claim|finding|effect|improvement|gain|conclusion)s?"
    r"|(?:it|this|that)\s+(?:holds?|is|was|would|does|applies|remains))\b[^.!?]{0,65}"
    r"\b(?:only|except|unless|restricted|limited|not|never|false|incorrect|refuted|unverified)\b"
    r"|^(?:不过|但是?|然而)?[，, ]*(?:这(?:一项?|个)?|该|此|上述)(?:结论|结果|说法|现象|提升|改进|优势)?"
    r"(?:并|却|也|仍|事实上|都|被|已被)*(?:仅|只|未|不|非|无法|尚未|局限|否定|推翻|证伪)",
    re.IGNORECASE,
)


def _sentence_parts(text: str) -> Iterator[tuple[int, str]]:
    start = 0
    for boundary in _SENTENCE_END.finditer(text):
        # A decimal is not a boundary. Nor is "Lee et al. report ...".
        if boundary.group() == "." and _ABBREVIATION.search(
            text, max(start, boundary.end() - 12), boundary.end(),
        ):
            continue
        yield from _strip_heading(text, start, boundary.end())
        start = boundary.end()
    yield from _strip_heading(text, start, len(text))


def _strip_heading(text: str, start: int, end: int) -> Iterator[tuple[int, str]]:
    left = start
    while left < end:
        if text[left].isspace():
            left += 1
        elif heading := _SECTION_LINE.match(text, left, end):
            left = heading.end()
        else:
            yield left, text[left:end].rstrip()
            return


def _sentences(text: str) -> Iterator[tuple[int, str]]:
    """Merge explicit attribution and follow-up caveats without rewriting the source."""
    start: int | None = None
    previous = ""
    stop = 0
    for offset, sentence in _sentence_parts(text):
        attached = _INTRODUCES_QUOTE.search(previous) or _QUALIFIES_PREVIOUS.search(sentence)
        if start is not None and not attached:
            yield start, text[start:stop]
            start = None
        if start is None:
            start = offset
        previous = sentence
        stop = offset + len(sentence)
    if start is not None:
        yield start, text[start:stop]


def sentence_window(text: str, *, has_previous: bool, has_next: bool) -> tuple[int, int]:
    """Ignore potentially incomplete outer sentences of an overlapping chunk."""
    units = list(_sentences(text))
    if has_previous:
        units = units[1:]
    if has_next and units:
        tail = units[-1][1].rstrip("”’」』\"'")
        if not tail.endswith((".", "。", "！", "？", "!", "?")) or _ABBREVIATION.search(tail):
            units.pop()
    if not units:
        return 0, 0
    last_start, last = units[-1]
    return units[0][0], last_start + len(last)


def evidence_sentences(text: str) -> list[str]:
    """Keep qualifiers on either side of a line wrap with the quoted text."""
    return [sentence for _, sentence in _sentences(text)]


def complete_quote_span(
    statement: str, text: str, start: int = 0, end: int | None = None,
) -> tuple[int, int] | None:
    """A substring cannot prove that a qualifier, attribution or negation was retained."""
    claim = " ".join(statement.split())
    if not claim:
        return None
    for offset, sentence in _sentences(text):
        stop = offset + len(sentence)
        if offset < start or (end is not None and stop > end):
            continue
        source = " ".join(sentence.split())
        if claim == source:
            return offset, stop
        if source.endswith((".", "。")) and claim == source[:-1].rstrip():
            return offset, offset + len(sentence[:-1].rstrip())
    return None
