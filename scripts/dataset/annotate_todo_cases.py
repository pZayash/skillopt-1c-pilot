#!/usr/bin/env python3
"""
Черновая разметка input/failure_mode для кейсов с TODO.
Не трогает ground_truth и уже размеченные поля.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

SPLITS_CYCLE = ["train"] * 7 + ["val"] * 2 + ["test"] * 1  # ~70/15/15 на десяток

_BAD_REGNAMES = frozenset({
    "НомерСтроки", "Организация", "Регистратор", "Период", "Активность",
})


def _register_from_source(source: str) -> str | None:
    """Имя регистра из пути metadata.source (канон для input)."""
    src = source.replace("\\", "/")
    for marker in (
        "conf/AccumulationRegisters/",
        "AccumulationRegisters/",
        "conf/InformationRegisters/",
        "InformationRegisters/",
    ):
        if marker in src:
            tail = src.split(marker, 1)[1]
            name = tail.split("/", 1)[0].strip()
            if name:
                return name
    return None


def _guess_failure_mode(gt: str) -> str:
    g = gt.upper()
    if "ПЕРВЫЕ 0" in g and "ПОМЕСТИТЬ" in g:
        return "нет ПЕРВЫЕ 0 / не ПОМЕСТИТЬ пустую ВТ"
    if "ОБЪЕДИНИТЬ" in g:
        return "вложенный запрос вместо ОБЪЕДИНИТЬ / только регистр"
    if ".ОСТАТКИ" in g or "ОСТАТКИ КАК" in g:
        return "обороты вместо остатков / неверный виртуальный регистр"
    if "ВЫБОР" in g and "ВИДДВИЖЕНИЯ" in g.replace(" ", ""):
        return "расход без минуса / без ВЫБОР по ВидДвижения"
    if "ЕСТЬ NULL" in g or "ЕСТЬNULL" in g:
        return "забыл ЕСТЬNULL / неверное условие NULL"
    if "ПОМЕСТИТЬ" in g and ";" in g:
        return "один пакет без ВТ / потерян пакет запроса"
    if "ПОМЕСТИТЬ" in g:
        return "без ПОМЕСТИТЬ / неверное имя ВТ"
    if "ЛЕВОЕ СОЕДИНЕНИЕ" not in g and "СОЕДИНЕНИЕ" in g:
        return "JOIN вместо ЛЕВОЕ СОЕДИНЕНИЕ"
    return "неверные поля / псевдонимы таблицы"


def _guess_input(gt: str, source: str) -> str:
    reg_name = _register_from_source(source)
    if not reg_name:
        reg = re.search(r"Регистр\w+\.(\w+)", gt)
        reg_name = reg.group(1) if reg else "регистра"
    if "ПЕРВЫЕ 0" in gt and "ПОМЕСТИТЬ" in gt:
        m = re.search(r"ПОМЕСТИТЬ\s+(\w+)", gt, re.I)
        vt = m.group(1) if m else "ВременнаяТаблица"
        return (
            f"Создать пустую ВТ «{vt}» со структурой движений регистра «{reg_name}» "
            f"(без строк данных, только схема). Источник: {source}."
        )
    if "ОБЪЕДИНИТЬ" in gt:
        return (
            f"Собрать ВТ перед записью движений регистра «{reg_name}»: строки из ВТ изменений "
            f"плюс актуальные движения по регистратору (&Регистратор, &Замещение). "
            f"Объединение — ОБЪЕДИНИТЬ ВСЕ, не подзапрос."
        )
    if ".Остатки" in gt or "ОСТАТКИ" in gt.upper():
        return (
            f"Запрос к остаткам регистра «{reg_name}» (виртуальная таблица .Остатки), "
            f"с отбором по условию из контекста модуля. Источник: {source}."
        )
    if "ПОМЕСТИТЬ" in gt and ";" in gt:
        return (
            f"Многошаговый запрос (пакеты через ;): сначала ВТ из параметра, затем "
            f"выборка/фильтр по регистру «{reg_name}». Источник: {source}."
        )
    if "ПОМЕСТИТЬ" in gt:
        m = re.search(r"ПОМЕСТИТЬ\s+(\w+)", gt, re.I)
        vt = m.group(1) if m else "ВременнаяТаблица"
        return (
            f"Поместить результат выборки во ВТ «{vt}» по движениям регистра «{reg_name}» "
            f"(параметры &Регистратор, &Замещение если есть в эталоне)."
        )
    return f"Написать запрос 1С по сценарию модуля ({source}), эквивалентный эталону."


def _input_has_bad_regname(text: str) -> bool:
    m = re.search(r"регистра «([^»]+)»", text)
    return bool(m and m.group(1) in _BAD_REGNAMES)


def annotate(path: Path, split_idx: int, *, fix_regname: bool = False) -> bool:
    data = json.loads(path.read_text(encoding="utf-8"))
    meta = data.setdefault("metadata", {})
    source = meta.get("source", path.name)
    gt = data.get("ground_truth", "")
    if fix_regname and data.get("input") and _input_has_bad_regname(data["input"]):
        data["input"] = _guess_input(gt, source)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True
    if data.get("input") != "TODO" and meta.get("failure_mode") != "TODO":
        return False
    gt = data.get("ground_truth", "")
    source = data.get("metadata", {}).get("source", path.name)
    if data.get("input") == "TODO":
        data["input"] = _guess_input(gt, source)
    meta = data.setdefault("metadata", {})
    if meta.get("failure_mode") == "TODO":
        meta["failure_mode"] = _guess_failure_mode(gt)
    if meta.get("split_hint") == "train" and path.stem >= "query-rule-0011":
        meta["split_hint"] = SPLITS_CYCLE[split_idx % len(SPLITS_CYCLE)]
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return True


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--cases-dir", type=Path, default=Path("skillopt/datasets/1c-query-rule/cases"))
    p.add_argument("--from-id", type=int, default=11, help="минимальный номер query-rule-NNNN")
    p.add_argument(
        "--fix-regname",
        action="store_true",
        help="переписать input с битым именем регистра (НомерСтроки и т.п.)",
    )
    args = p.parse_args()
    n = 0
    idx = 0
    for path in sorted(args.cases_dir.glob("query-rule-*.json")):
        num = int(path.stem.split("-")[-1])
        if num < args.from_id:
            continue
        if annotate(path, idx, fix_regname=args.fix_regname):
            n += 1
            idx += 1
    print(json.dumps({"annotated": n}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
