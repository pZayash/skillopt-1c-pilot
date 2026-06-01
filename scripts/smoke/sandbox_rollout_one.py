#!/usr/bin/env python3
"""Один rollout Composer в sandbox (без SkillOpt reflect/openai)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from skillopt.adapters.cursor_composer import CursorComposerTarget  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--skill-file", type=Path, required=True)
    p.add_argument("--task", type=str, default="")
    p.add_argument("--task-file", type=Path, default=None)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--timeout", type=float, default=180.0)
    args = p.parse_args()

    skill = args.skill_file.read_text(encoding="utf-8")
    task = args.task
    if args.task_file:
        task = args.task_file.read_text(encoding="utf-8").strip()

    target = CursorComposerTarget(timeout_s=args.timeout)
    res = target.rollout(skill_text=skill, task_input=task)
    payload = {
        "text": res.text,
        "status": res.status,
        "duration_ms": res.duration_ms,
        "usage": res.usage,
        "model": res.model,
        "error": res.error,
        "fail_reason": res.fail_reason,
        "events_count": len(res.events),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if res.text.strip() else 1


if __name__ == "__main__":
    raise SystemExit(main())
