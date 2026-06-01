"""
Детерминированный excerpt SKILL.md для reflect-prompt (≤ max_tokens).

Стратегия (комбинация A+B+C из r4):
1. Якорь `## {failure_mode}` — если есть раздел, вернуть intro + раздел целиком.
2. Иначе score по заголовкам `##` vs слова failure_mode — лучший раздел + intro.
3. Fallback: первые max_tokens символов от начала (sliding window).
"""

from __future__ import annotations

import re

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+)$", re.MULTILINE)


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 3)


def _truncate_to_tokens(text: str, max_tokens: int) -> str:
    max_chars = max(1, max_tokens * 3 - 24)
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars].rstrip()
    suffix = "\n\n… [excerpt truncated]"
    while cut and _approx_tokens(cut + suffix) > max_tokens:
        cut = cut[: max(len(cut) - 120, 0)].rstrip()
    return cut + suffix


def _split_sections(skill_md: str) -> tuple[str, list[tuple[str, str]]]:
    """Intro до первого ## + список (heading, body)."""
    matches = list(_HEADING_RE.finditer(skill_md))
    if not matches:
        return skill_md.strip(), []
    intro = skill_md[: matches[0].start()].strip()
    sections: list[tuple[str, str]] = []
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(skill_md)
        heading = m.group(2).strip()
        body = skill_md[start:end].strip()
        sections.append((heading, body))
    return intro, sections


def _score_heading(heading: str, failure_mode: str | None) -> int:
    if not failure_mode:
        return 0
    h = heading.lower()
    fm = failure_mode.lower().replace("_", " ")
    score = 0
    for word in fm.split():
        if len(word) > 2 and word in h:
            score += 3
    if fm.replace(" ", "_") in heading.lower() or fm in h:
        score += 5
    keywords = {
        "объедин": ["union", "объедин", "вт", "временн", "join"],
        "подзапрос": ["union", "объедин", "вт", "join"],
        "первые 0": ["пуст", "перв", "временн", "вт"],
        "пустую вт": ["пуст", "перв", "временн"],
        "виддвижения": ["движен", "расход", "приход", "минус", "join", "subquery", "выбор"],
        "расход без": ["движен", "расход", "вид", "join", "subquery"],
        "псевдоним": ["неоднознач", "псевдоним", "join", "пол"],
        "остатков": ["virtual", "остат", "оборот", "virtual table"],
        "обороты": ["virtual", "остат", "оборот", "virtual table"],
        "естьnull": ["null", "услов", "where", "join"],
        "пакет": ["временн", "пакет", "запрос", "вт"],
        "без вт": ["временн", "пакет", "помест"],
        "vt_missing": ["временн", "поместить", "вт"],
        "first_zero": ["первые 0", "пуст"],
        "join_ambiguity": ["неоднознач", "псевдоним", "join"],
        "virtual_table": ["виртуаль", "остатки", "оборот"],
        "syntax": ["синтакс", "запрос"],
        "format": ["формат", "fence"],
    }
    fm_lower = failure_mode.lower()
    for phrase, hints in keywords.items():
        if phrase in fm_lower:
            for hint in hints:
                if hint in h:
                    score += 2
    return score


class ExcerptResult:
    __slots__ = ("text", "strategy", "section_heading")

    def __init__(self, *, text: str, strategy: str, section_heading: str | None) -> None:
        self.text = text
        self.strategy = strategy
        self.section_heading = section_heading


def excerpt_skill(
    skill_md: str,
    failure_mode: str | None = None,
    *,
    max_tokens: int = 4000,
) -> str:
    return excerpt_skill_meta(skill_md, failure_mode, max_tokens=max_tokens).text


def excerpt_skill_meta(
    skill_md: str,
    failure_mode: str | None = None,
    *,
    max_tokens: int = 4000,
) -> ExcerptResult:
    """Excerpt + метаданные стратегии (для smoke_excerpt)."""
    intro_max = min(1500, max_tokens // 2)
    intro, sections = _split_sections(skill_md)
    intro_part = _truncate_to_tokens(intro, intro_max)

    if not sections:
        text = _truncate_to_tokens(skill_md, max_tokens)
        return ExcerptResult(text=text, strategy="C", section_heading=None)

    if failure_mode:
        fm_norm = failure_mode.strip().lower().replace("_", " ")
        for heading, body in sections:
            if heading.lower().replace("_", " ") == fm_norm:
                combined = f"{intro_part}\n\n{body}"
                return ExcerptResult(
                    text=_truncate_to_tokens(combined, max_tokens),
                    strategy="A",
                    section_heading=heading,
                )

    best = max(sections, key=lambda s: _score_heading(s[0], failure_mode or ""))
    if _score_heading(best[0], failure_mode or "") > 0:
        combined = f"{intro_part}\n\n{best[1]}"
        return ExcerptResult(
            text=_truncate_to_tokens(combined, max_tokens),
            strategy="B",
            section_heading=best[0],
        )

    return ExcerptResult(
        text=_truncate_to_tokens(skill_md, max_tokens),
        strategy="C",
        section_heading=None,
    )


def log_excerpt_stats(full: str, excerpt: str, *, label: str = "reflect") -> None:
    import sys

    print(
        f"[{label}] skill excerpt: ~{_approx_tokens(excerpt)} tok "
        f"(full ~{_approx_tokens(full)} tok, {100 * len(excerpt) // max(1, len(full))}%)",
        file=sys.stderr,
    )
