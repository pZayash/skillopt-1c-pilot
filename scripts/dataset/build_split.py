#!/usr/bin/env python3
"""Собрать split/{train,val,test}/ из cases/*.json — детерминированный hash 70/15/15."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

DEFAULT_ROOT = Path("skillopt/datasets/1c-query-rule")
VALID_SPLITS = frozenset({"train", "val", "test"})


def split_for_case_id(case_id: str) -> str:
    """SHA1(case_id) % 100 → train 0..69, val 70..84, test 85..99."""
    digest = hashlib.sha1(case_id.encode("utf-8")).hexdigest()
    bucket = int(digest, 16) % 100
    if bucket <= 69:
        return "train"
    if bucket <= 84:
        return "val"
    return "test"


def build_split(
    root: Path,
    *,
    clean: bool,
    update_hints: bool,
    use_hash: bool,
) -> dict:
    cases_dir = root / "cases"
    split_root = root / "split"
    if clean and split_root.is_dir():
        for sub in split_root.iterdir():
            if sub.is_dir():
                shutil.rmtree(sub)

    counts: dict[str, int] = {s: 0 for s in VALID_SPLITS}
    manual_in_val_test: list[str] = []

    for case_path in sorted(cases_dir.glob("query-rule-*.json")):
        data = json.loads(case_path.read_text(encoding="utf-8"))
        case_id = str(data.get("id") or case_path.stem)
        if use_hash:
            split = split_for_case_id(case_id)
        else:
            split = data.get("metadata", {}).get("split_hint", "train")
            if split not in VALID_SPLITS:
                split = "train"

        if update_hints:
            meta = data.setdefault("metadata", {})
            if meta.get("split_hint") != split:
                meta["split_hint"] = split
                case_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        num = int(case_path.stem.split("-")[-1])
        if num <= 10 and split != "train":
            manual_in_val_test.append(case_id)

        dst_dir = split_root / split
        dst_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(case_path, dst_dir / case_path.name)
        counts[split] += 1

    return {
        "total": sum(counts.values()),
        **counts,
        "manual_0001_0010_not_train": manual_in_val_test,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    p.add_argument("--clean", action="store_true", help="очистить split/ перед копированием")
    p.add_argument("--update-hints", action="store_true", help="записать split_hint в cases/*.json")
    p.add_argument(
        "--legacy-hints",
        action="store_true",
        help="брать split из metadata.split_hint (старое поведение)",
    )
    args = p.parse_args()
    result = build_split(
        args.root,
        clean=args.clean,
        update_hints=args.update_hints,
        use_hash=not args.legacy_hints,
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
