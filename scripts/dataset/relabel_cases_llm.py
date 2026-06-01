#!/usr/bin/env python3
"""
LLM-переразметка input/failure_mode для кейсов 1c-query-rule без leak решения.

Backend: cursor_chat (gpt-5.5, reasoning: low).
Формат ответа: XML <case> с CDATA (rails, не JSON mode).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from skillopt.adapters.cursor_chat import (  # noqa: E402
    ParseError,
    chat_gpt55,
    configure_cursor_chat,
)

CASE_RE = re.compile(r"<case\b[^>]*>.*?</case>", re.DOTALL | re.IGNORECASE)

BLACKLIST = (
    "ВЫБРАТЬ",
    "ПОМЕСТИТЬ",
    "ПЕРВЫЕ",
    "ОБЪЕДИНИТЬ",
    "СОЕДИНЕНИЕ",
    ".Остатки",
    ".Обороты",
    "ВТ",
    "ВременнаяТаблица",
    "ЕстьNULL",
    "ЕСТЬNULL",
    "ВЫБОР",
)

SYSTEM_PROMPT = """\
Ты редактор тренировочных кейсов 1С:УНФ (скилл генерации запросов).

Цель: переписать поле input так, чтобы оно описывало **бизнес-задачу** разработчика,
**без подсказки техники реализации** (язык запросов 1С, синтаксис, операторы, виртуальные таблицы).

Запрещено в новом input:
- ключевые слова языка запросов: ВЫБРАТЬ, ПОМЕСТИТЬ, ПЕРВЫЕ, ОБЪЕДИНИТЬ, СОЕДИНЕНИЕ, ВЫБОР, ЕСТЬNULL;
- аббревиатуру «ВТ», «временная таблица» как термин реализации;
- `.Остатки`, `.Обороты`, «виртуальная таблица»;
- прямые указания «используй ОБЪЕДИНИТЬ», «не подзапрос» и т.п.

Допустимо: имена регистров/документов/измерений из метаданных, параметры &Имя,
бизнес-смысл («собрать движения перед записью», «остатки на дату»).

failure_mode: оставь как есть, если эвристика верна; иначе уточни одной короткой фразой на русском.

Ответ — **только** один XML-блок:

```xml
<case>
  <input><![CDATA[...новый input...]]></input>
  <failure_mode><![CDATA[...]]></failure_mode>
</case>
```

Без markdown fences вокруг XML. Преамбула до <case> — максимум одно короткое предложение.
"""


def _elem_cdata(parent: ET.Element, tag: str) -> str:
    el = parent.find(tag)
    if el is None:
        return ""
    return (el.text or "").strip()


def extract_case_xml(text: str) -> dict[str, str]:
    if not text or not text.strip():
        raise ParseError("empty LLM response")
    matches = list(CASE_RE.finditer(text))
    if not matches:
        raise ParseError("no <case> block")
    if len(matches) > 1:
        raise ParseError(f"expected 1 <case>, found {len(matches)}")
    try:
        root = ET.fromstring(matches[0].group(0))
    except ET.ParseError as e:
        raise ParseError(f"XML parse error: {e}") from e
    if root.tag.lower() != "case":
        raise ParseError(f"root must be case, got {root.tag}")
    inp = _elem_cdata(root, "input")
    fm = _elem_cdata(root, "failure_mode")
    if not inp:
        raise ParseError("empty <input>")
    return {"input": inp, "failure_mode": fm}


def _blacklist_hits(text: str) -> list[str]:
    upper = text.upper()
    hits: list[str] = []
    for word in BLACKLIST:
        w = word.upper()
        if w == "ВТ":
            if re.search(r"(?<![А-ЯA-Z0-9_])ВТ(?![А-ЯA-Z0-9_])", upper):
                hits.append(word)
            continue
        if w in upper:
            hits.append(word)
    return hits


def _parse_range(spec: str) -> tuple[int, int]:
    a, b = spec.split("-", 1)
    return int(a), int(b)


def _case_nums(path: Path) -> int:
    return int(path.stem.split("-")[-1])


def _build_user_prompt(data: dict) -> str:
    meta = data.get("metadata") or {}
    return (
        f"case_id: {data.get('id', '')}\n"
        f"metadata.source: {meta.get('source', '')}\n"
        f"failure_mode (эвристика): {meta.get('failure_mode', '')}\n\n"
        f"--- текущий input ---\n{data.get('input', '')}\n\n"
        f"--- ground_truth (только для понимания задачи, НЕ цитировать в input) ---\n"
        f"{data.get('ground_truth', '')[:8000]}\n"
    )


def relabel_one(
    path: Path,
    *,
    dry_run: bool,
    strict: bool,
    timeout_s: float,
    retries: int = 3,
) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    old_input = data.get("input", "")
    old_fm = (data.get("metadata") or {}).get("failure_mode", "")
    user = _build_user_prompt(data)
    last_err = ""
    parsed: dict[str, str] | None = None
    raw = None
    for attempt in range(retries):
        extra = ""
        if attempt:
            extra = (
                "\n\nПОВТОР: в прошлой версии input попали запрещённые слова языка запросов. "
                "Перепиши ещё раз, строго без: ВЫБРАТЬ, ПОМЕСТИТЬ, ПЕРВЫЕ, ОБЪЕДИНИТЬ, "
                "СОЕДИНЕНИЕ, ВЫБОР, ЕСТЬNULL, «ВТ», «временная таблица», .Остатки, .Обороты."
            )
        raw = chat_gpt55(
            SYSTEM_PROMPT,
            user + extra,
            timeout_s=timeout_s,
            model_params={"reasoning": "low", "context": "272k", "fast": "false"},
        )
        if raw.status not in ("finished", "completed", "ok") or not raw.text:
            last_err = raw.error or f"status={raw.status}"
            continue
        try:
            parsed = extract_case_xml(raw.text)
        except ParseError as e:
            last_err = str(e)
            continue
        hits = _blacklist_hits(parsed["input"])
        if strict and hits:
            last_err = f"blacklist in input: {hits}"
            continue
        break
    if not parsed or raw is None:
        raise RuntimeError(last_err or "relabel failed")
    new_fm = parsed["failure_mode"] or old_fm
    if not dry_run:
        data["input"] = parsed["input"]
        meta = data.setdefault("metadata", {})
        if new_fm:
            meta["failure_mode"] = new_fm
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    usage = raw.usage or {}
    return {
        "id": data.get("id", path.stem),
        "old_input_len": len(old_input),
        "new_input_len": len(parsed["input"]),
        "failure_mode_changed": new_fm != old_fm,
        "blacklist_hits": hits,
        "usage": usage,
        "old_input_preview": old_input[:120],
        "new_input_preview": parsed["input"][:120],
    }


def backup_cases(cases_dir: Path, backup_root: Path) -> Path:
    if backup_root.exists():
        return backup_root
    backup_root.mkdir(parents=True)
    for path in sorted(cases_dir.glob("query-rule-*.json")):
        shutil.copy2(path, backup_root / path.name)
    return backup_root


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--cases-dir", type=Path, default=REPO / "skillopt/datasets/1c-query-rule/cases")
    p.add_argument("--range", dest="range_spec", default="0011-0120", help="NNNN-MMMM")
    p.add_argument("--ids", nargs="*", help="конкретные номера: 0011 0030")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--strict", action="store_true", default=True)
    p.add_argument("--no-strict", action="store_false", dest="strict")
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--timeout", type=float, default=120.0)
    p.add_argument("--backup", action="store_true", help="cases.bak-YYYYMMDD перед записью")
    p.add_argument("--report", type=Path, default=None, help="JSON отчёт")
    args = p.parse_args()

    configure_cursor_chat(timeout_s=args.timeout)
    cases_dir = args.cases_dir
    lo, hi = _parse_range(args.range_spec) if not args.ids else (0, 9999)

    paths: list[Path] = []
    for path in sorted(cases_dir.glob("query-rule-*.json")):
        num = _case_nums(path)
        if args.ids:
            if f"{num:04d}" in args.ids or str(num) in args.ids:
                paths.append(path)
        elif lo <= num <= hi:
            paths.append(path)

    if not paths:
        print(json.dumps({"error": "no cases matched"}, ensure_ascii=False))
        return 1

    if args.backup and not args.dry_run:
        tag = date.today().strftime("%Y%m%d")
        bak = cases_dir.parent / f"cases.bak-{tag}"
        backup_cases(cases_dir, bak)
        print(f"backup: {bak}", file=sys.stderr)

    results: list[dict] = []
    errors: list[dict] = []
    t0 = time.time()

    def _run(path: Path) -> None:
        try:
            row = relabel_one(path, dry_run=args.dry_run, strict=args.strict, timeout_s=args.timeout)
            results.append(row)
            print(f"OK {row['id']} len {row['old_input_len']}→{row['new_input_len']}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            errors.append({"id": path.stem, "error": str(e)[:300]})
            print(f"FAIL {path.stem}: {e}", file=sys.stderr)

    workers = max(1, min(args.workers, 2))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_run, path) for path in paths]
        for _ in as_completed(futs):
            pass

    total_in = sum(int(r.get("usage", {}).get("input_tokens") or 0) for r in results)
    total_out = sum(int(r.get("usage", {}).get("output_tokens") or 0) for r in results)
    cost_usd = (total_in * 5 + total_out * 30) / 1_000_000
    fm_changed = sum(1 for r in results if r.get("failure_mode_changed"))

    summary = {
        "n": len(paths),
        "ok": len(results),
        "fail": len(errors),
        "failure_mode_changed_pct": round(100 * fm_changed / max(1, len(results)), 1),
        "cost_usd_est": round(cost_usd, 4),
        "wall_s": round(time.time() - t0, 1),
        "dry_run": args.dry_run,
        "errors": errors[:20],
        "samples": results[:5],
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
