#!/usr/bin/env python3
"""Smoke env: dataloader + один rollout без SkillOpt train (sandbox или хост)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = ROOT / "tools" / "skillopt"
if not UPSTREAM.is_dir():
    print("ERROR: нет tools/skillopt — сначала tools/skillopt-sync/sync.py", file=sys.stderr)
    raise SystemExit(2)
sys.path.insert(0, str(UPSTREAM))
os.chdir(ROOT)

from skillopt.envs.onec_query_rule.adapter import OneCQueryRuleAdapter  # noqa: E402


def main() -> int:
    cfg = {
        "env": "onec_query_rule",
        "split_mode": "split_dir",
        "split_dir": "skillopt/datasets/1c-query-rule/split",
        "limit": 1,
        "out_root": str(ROOT / "tmp" / "verify_onec_env"),
    }
    adapter = OneCQueryRuleAdapter(
        split_dir=cfg["split_dir"],
        split_mode="split_dir",
        limit=1,
        workers=1,
    )
    adapter.setup(cfg)
    batch = adapter.dataloader.build_train_batch(batch_size=1, seed=42)
    items = list(batch.payload or [])
    if not items:
        print("ERROR: train batch пуст", file=sys.stderr)
        return 1
    skill = Path(".cursor/skills/1c-query-rule/SKILL.md").read_text(encoding="utf-8")
    out_dir = cfg["out_root"]
    results = adapter.rollout(items, skill, out_dir)
    print(json.dumps(results[0], ensure_ascii=False, indent=2)[:4000])
    return 0 if results else 1


if __name__ == "__main__":
    raise SystemExit(main())
