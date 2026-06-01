#!/usr/bin/env python3
"""
Прототип майнера кейсов для скилла 1c-query-rule.

Сканирует BSL working tree (`conf/**/*.bsl`), извлекает тексты запросов 1С
(`"ВЫБРАТЬ ..."` / `"SELECT ..."`) и пишет JSON-кейсы по схеме
docs/ai/skillopt-датасеты.md.

`input` в прототипе = "TODO" — заполняется отдельно (вручную или LLM-разметкой
по тексту запроса). Git-история не используется; для роста датасета до 120+
позже добавим майнер из коммитов.

Запуск: bash tools/sandbox/run.sh python tools/skillopt-mine-cases/mine_query_rule.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterator

SKILL = "1c-query-rule"

QUERY_HEAD = re.compile(
    r'"\s*(ВЫБРАТЬ|SELECT|УНИЧТОЖИТЬ|DROP|УДАЛИТЬ|DELETE)\b',
    re.IGNORECASE,
)

MIN_QUERY_LEN = 80  # символов после нормализации (без пробелов/|)


@dataclass
class Case:
    id: str
    skill: str
    input: str
    ground_truth: str
    metadata: dict


def extract_queries(text: str) -> Iterator[tuple[int, str]]:
    """
    Извлекает BSL-строки запросов. Возвращает (line_no, body),
    body — содержимое внутри обрамляющих кавычек.
    """
    i = 0
    while i < len(text):
        m = QUERY_HEAD.search(text, i)
        if not m:
            return
        start = m.start() + 1  # после открывающей "
        # ищем закрывающую " с учётом экранирования ""
        j = start
        while j < len(text):
            if text[j] == '"':
                if j + 1 < len(text) and text[j + 1] == '"':
                    j += 2
                    continue
                break
            j += 1
        if j >= len(text):
            i = m.end()
            continue
        body = text[start:j]
        clean = re.sub(r"[\s|]+", "", body)
        if len(clean) >= MIN_QUERY_LEN:
            line_no = text.count("\n", 0, m.start()) + 1
            yield line_no, body
        i = j + 1


def query_fingerprint(q: str) -> str:
    norm = re.sub(r"[\s|]+", " ", q).strip().lower()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()


def make_case(seq: int, file_path: Path, line_no: int, query: str) -> Case:
    return Case(
        id=f"query-rule-{seq:04d}",
        skill=SKILL,
        input="TODO",
        ground_truth=query,
        metadata={
            "failure_mode": "TODO",
            "source": f"{file_path.as_posix()}:{line_no}",
            "split_hint": "train",
        },
    )


def _next_seq(out_dir: Path) -> int:
    max_seq = 0
    for path in out_dir.glob("query-rule-*.json"):
        m = re.match(r"query-rule-(\d+)\.json$", path.name)
        if m:
            max_seq = max(max_seq, int(m.group(1)))
    return max_seq + 1


def _bsl_files_with_queries(root: Path) -> list[Path]:
    """Узкий список файлов (grep), не полный rglob conf/."""
    try:
        out = subprocess.check_output(
            [
                "grep",
                "-rl",
                "--include=*.bsl",
                "-E",
                r'"(ВЫБРАТЬ|SELECT|УНИЧТОЖИТЬ|DROP|УДАЛИТЬ|DELETE)',
                str(root),
            ],
            text=True,
            errors="replace",
        )
    except subprocess.CalledProcessError:
        return []
    paths = []
    for line in out.strip().split("\n"):
        if not line:
            continue
        p = Path(line)
        if p.is_file():
            paths.append(p)
    return sorted(paths)


def _load_seen_fingerprints(out_dir: Path) -> set[str]:
    seen: set[str] = set()
    if not out_dir.is_dir():
        return seen
    for path in out_dir.glob("query-rule-*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            seen.add(query_fingerprint(data.get("ground_truth", "")))
        except (OSError, json.JSONDecodeError, KeyError):
            continue
    return seen


def mine(
    root: Path,
    limit: int,
    max_per_file: int,
    *,
    start_seq: int = 1,
    seen: set[str] | None = None,
) -> list[Case]:
    cases: list[Case] = []
    if seen is None:
        seen = set()
    seq = start_seq

    bsl_files = _bsl_files_with_queries(root)
    print(f"[mine] BSL с запросами в {root}: {len(bsl_files)}", file=sys.stderr)

    for path in bsl_files:
        if len(cases) >= limit:
            break
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            print(f"[skip] {path}: {e}", file=sys.stderr)
            continue

        per_file = 0
        for line_no, q in extract_queries(text):
            if per_file >= max_per_file:
                break
            fp = query_fingerprint(q)
            if fp in seen:
                continue
            seen.add(fp)
            rel = path.relative_to(root.parent if root.name != "" else root)
            cases.append(make_case(seq, rel, line_no, q))
            seq += 1
            per_file += 1
            if len(cases) >= limit:
                break

    return cases


def write_cases(cases: list[Case], out_dir: Path, dry_run: bool) -> int:
    """Пишет только новые id; существующие JSON не перезаписывает."""
    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    for c in cases:
        target = out_dir / f"{c.id}.json"
        if target.is_file():
            print(f"[skip] {target.name} уже есть", file=sys.stderr)
            continue
        payload = json.dumps(asdict(c), ensure_ascii=False, indent=2)
        if dry_run:
            print(f"[dry] {target}  src={c.metadata['source']}  "
                  f"gt={len(c.ground_truth)}ch", file=sys.stderr)
        else:
            target.write_text(payload + "\n", encoding="utf-8")
        written += 1
    return written


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path, default=Path("conf"),
                   help="корень сканирования BSL")
    p.add_argument("--limit", type=int, default=10,
                   help="макс. новых кейсов за прогон (если не задан --target-total)")
    p.add_argument("--target-total", type=int, default=0,
                   help="целевое число файлов в --out (добор без перезаписи)")
    p.add_argument("--max-per-file", type=int, default=2,
                   help="макс. кейсов из одного файла")
    p.add_argument("--out", type=Path,
                   default=Path("skillopt/datasets/1c-query-rule/cases"))
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    existing = len(list(args.out.glob("query-rule-*.json")))
    if args.target_total > 0:
        need = max(0, args.target_total - existing)
        limit = need if need else 0
        print(f"[mine] в каталоге {existing}, добор до {args.target_total} → +{limit}",
              file=sys.stderr)
    else:
        limit = args.limit

    if limit <= 0:
        print("[mine] нечего добавлять", file=sys.stderr)
        return 0

    seen = _load_seen_fingerprints(args.out)
    start_seq = _next_seq(args.out)
    cases = mine(args.root, limit, args.max_per_file, start_seq=start_seq, seen=seen)
    print(f"[mine] новых кандидатов: {len(cases)}", file=sys.stderr)
    written = write_cases(cases, args.out, args.dry_run)
    total = len(list(args.out.glob("query-rule-*.json")))
    print(f"[mine] записано: {written}, всего в каталоге: {total}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
