#!/usr/bin/env python3
"""Stress-test excerpt_skill на раздутом SKILL (~30k tok)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from skillopt.envs.onec_query_rule.skill_excerpt import (  # noqa: E402
    _approx_tokens,
    _split_sections,
    excerpt_skill_meta,
)

TOP_FAILURE_MODES = [
    "вложенный запрос вместо ОБЪЕДИНИТЬ / только регистр",
    "нет ПЕРВЫЕ 0 / не ПОМЕСТИТЬ пустую ВТ",
    "расход без минуса / без ВЫБОР по ВидДвижения",
    "неверные поля / псевдонимы таблицы",
    "обороты вместо остатков / неверный виртуальный регистр",
    "забыл ЕСТЬNULL / неверное условие NULL",
    "один пакет без ВТ / потерян пакет запроса",
]


def bloat_skill(skill_md: str, *, repeat: int = 3) -> str:
    intro, sections = _split_sections(skill_md)
    if not sections:
        return skill_md * repeat
    chunks = [intro]
    for _ in range(repeat):
        for _, body in sections:
            chunks.append(body)
    return "\n\n".join(chunks)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument(
        "--skill",
        type=Path,
        default=REPO / ".cursor/skills/1c-query-rule/SKILL.md",
    )
    p.add_argument("--repeat", type=int, default=3)
    p.add_argument("--max-tokens", type=int, default=4000)
    p.add_argument("--out", type=Path, default=REPO / "handoffs/skillopt-pilot/smoke_excerpt_results.json")
    args = p.parse_args()

    skill = args.skill.read_text(encoding="utf-8")
    bloated = bloat_skill(skill, repeat=args.repeat)
    rows: list[dict] = []
    ab_ok = 0
    for fm in TOP_FAILURE_MODES:
        res = excerpt_skill_meta(bloated, fm, max_tokens=args.max_tokens)
        tok = _approx_tokens(res.text)
        section_ok = bool(res.section_heading)
        if res.strategy in ("A", "B"):
            ab_ok += 1
        rows.append(
            {
                "failure_mode": fm,
                "excerpt_tokens": tok,
                "strategy_used": res.strategy,
                "section_heading": res.section_heading,
                "section_found": section_ok,
                "within_budget": tok <= args.max_tokens,
            }
        )

    bloated_tok = _approx_tokens(bloated)
    summary = {
        "bloated_tokens": bloated_tok,
        "repeat": args.repeat,
        "max_tokens": args.max_tokens,
        "ab_strategies": ab_ok,
        "ab_target": 5,
        "pass_ab": ab_ok >= 5,
        "rows": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"bloated ~{bloated_tok} tok | A/B ok {ab_ok}/7")
    print(f"{'failure_mode':<55} {'tok':>5} {'str':>3} section")
    print("-" * 90)
    for r in rows:
        fm_short = r["failure_mode"][:52] + ("..." if len(r["failure_mode"]) > 52 else "")
        print(
            f"{fm_short:<55} {r['excerpt_tokens']:>5} {r['strategy_used']:>3} "
            f"{(r['section_heading'] or '-')[:30]}"
        )
    return 0 if ab_ok >= 5 and all(r["within_budget"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
