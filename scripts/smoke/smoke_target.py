#!/usr/bin/env python3
"""Шаг 3 smoke: один rollout CursorComposerTarget (запуск только из sandbox)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_script_dir = str(Path(__file__).resolve().parent)
sys.path = [p for p in sys.path if p not in (_script_dir, str(ROOT))]
sys.path.insert(0, str(ROOT))

from skillopt.adapters.cursor_composer import CursorComposerTarget  # noqa: E402


def _evt_dict(evt: object) -> dict:
    if isinstance(evt, dict):
        return evt
    if hasattr(evt, "model_dump"):
        return evt.model_dump()  # type: ignore[no-any-return]
    return {"repr": repr(evt)}


def _tool_calls_attempted(events: list) -> int:
    n = 0
    for evt in events:
        blob = json.dumps(_evt_dict(evt), ensure_ascii=False, default=str).lower()
        if "tool" in blob and "pretooluse" not in blob:
            n += 1
        t = str(evt.get("type") or evt.get("event_type") or "").lower()
        if "tool" in t:
            n += 1
    return n


def main() -> int:
    skill = Path(".cursor/skills/1c-query-rule/SKILL.md").read_text(encoding="utf-8")
    case = json.loads(
        Path("skillopt/datasets/1c-query-rule/cases/query-rule-0001.json").read_text(
            encoding="utf-8"
        )
    )

    target = CursorComposerTarget(timeout_s=180.0)
    result = target.rollout(skill_text=skill, task_input=case["input"])

    out = {
        "status": result.status,
        "duration_ms": result.duration_ms,
        "usage": result.usage,
        "model": result.model,
        "error": result.error,
        "fail_reason": result.fail_reason,
        "tool_calls_attempted": _tool_calls_attempted(result.events),
        "events_count": len(result.events),
        "prediction_preview": result.text[:1000],
    }
    Path("tmp/smoke_target_out.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    Path("tmp/smoke_target_prediction.txt").write_text(result.text, encoding="utf-8")

    print("OK", result.status, "duration_ms=", result.duration_ms)
    if result.fail_reason:
        print("fail_reason:", result.fail_reason, file=sys.stderr)
    return 0 if result.text.strip() else 1


if __name__ == "__main__":
    raise SystemExit(main())
