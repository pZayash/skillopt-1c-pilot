#!/usr/bin/env python3
"""Один вызов cursor_chat в sandbox: JSON file или stdin → JSON file или stdout."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skillopt.adapters.cursor_chat import chat_gpt55  # noqa: E402


def _run(payload: dict) -> dict:
    res = chat_gpt55(
        payload["system"],
        payload["user"],
        timeout_s=float(payload.get("timeout_s", 120)),
        model_id=str(payload.get("model_id", "gpt-5.5")),
        model_params=payload.get("model_params"),
    )
    return {
        "text": res.text,
        "status": res.status,
        "duration_ms": res.duration_ms,
        "run_id": res.run_id,
        "usage": res.usage,
        "tool_calls": res.tool_calls,
        "error": res.error,
        "request_id": res.request_id,
        "events_count": len(res.events),
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--payload-file", type=Path, default=None)
    p.add_argument("--out", type=Path, default=None)
    args = p.parse_args()

    if args.payload_file:
        raw = args.payload_file.read_text(encoding="utf-8")
    else:
        raw = sys.stdin.read()
    payload = json.loads(raw)
    out = _run(payload)
    text = json.dumps(out, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    ok = out["status"] in ("finished", "completed", "ok") and bool(out.get("text"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
