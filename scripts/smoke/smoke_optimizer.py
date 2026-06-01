#!/usr/bin/env python3
"""
Smoke: gpt-5.5 через cursor_chat backend (reflect-LLM).

Пример:
    PYTHONUTF8=1 .venv-skillopt/Scripts/python.exe skillopt/scripts/smoke_optimizer.py \\
        --prompts-dir skillopt/scripts/smoke_optimizer_prompts \\
        --out handoffs/skillopt-pilot/smoke_optimizer_results.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

try:
    from dotenv import load_dotenv  # type: ignore

    load_dotenv()
except ImportError:
    pass

from skillopt.adapters.cursor_chat import (  # noqa: E402
    ParseError,
    chat_gpt55,
    configure_cursor_chat,
    extract_patch,
)


def _bash_for_subprocess() -> str:
    for cand in (
        os.environ.get("BASH", "").strip(),
        "/usr/bin/bash",
        "C:/Program Files/Git/usr/bin/bash.exe",
        "C:/Program Files/Git/bin/bash.exe",
    ):
        if cand and Path(cand).is_file():
            return cand
    return "bash"


def _use_sandbox() -> bool:
    if os.environ.get("SKILLOPT_SMOKE_IN_SANDBOX"):
        return False
    if os.environ.get("SKILLOPT_FORCE_HOST_SMOKE", "").lower() in ("1", "true", "yes"):
        return False
    return platform.system() == "Windows"


def _reexec_in_sandbox(argv: list[str]) -> int:
    """Composer SDK на Windows-хосте — WinError 10038; в sandbox — ок."""
    bash = _bash_for_subprocess()
    script = "skillopt/scripts/smoke_optimizer.py"
    args_tail = " ".join(json.dumps(a) for a in argv[1:])
    inner = (
        "export SKILLOPT_SMOKE_IN_SANDBOX=1 PYTHONUTF8=1 PYTHONPATH=/workspace && "
        "python -m pip install -q cursor-sdk python-dotenv 2>/dev/null; "
        f"python {json.dumps(script)}{(' ' + args_tail) if args_tail else ''}"
    )
    proc = subprocess.run(
        [bash, "tools/sandbox/run.sh", "bash", "-c", inner],
        cwd=str(REPO),
        text=True,
    )
    return int(proc.returncode)


def _load_prompt_file(path: Path) -> tuple[str, str]:
    raw = path.read_text(encoding="utf-8")
    if "---SYSTEM---" not in raw or "---USER---" not in raw:
        raise ValueError(f"bad prompt format: {path}")
    system, rest = raw.split("---SYSTEM---", 1)[1].split("---USER---", 1)
    return system.strip(), rest.strip()


def _percentile(values: list[int], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * p / 100.0
    f = int(k)
    c = min(f + 1, len(ordered) - 1)
    if f == c:
        return float(ordered[f])
    return ordered[f] + (ordered[c] - ordered[f]) * (k - f)


def run_smoke(
    prompts_dir: Path,
    out_path: Path,
    *,
    timeout_s: float = 120.0,
    max_prompts: int | None = None,
) -> dict:
    configure_cursor_chat(timeout_s=timeout_s)
    files = sorted(prompts_dir.glob("*.txt"))
    if max_prompts:
        files = files[:max_prompts]

    results: list[dict] = []
    for i, pf in enumerate(files, 1):
        system, user = _load_prompt_file(pf)
        print(f"[{i}/{len(files)}] {pf.name} ...", file=sys.stderr, flush=True)
        chat = chat_gpt55(system, user, timeout_s=timeout_s)

        parse_ok = False
        patches_extracted = 0
        parse_error: str | None = None
        if chat.status in ("finished", "completed", "ok") and chat.text:
            try:
                patch = extract_patch(chat.text)
                if patch:
                    parse_ok = True
                    patches_extracted = len(patch.get("edits", []))
            except ParseError as e:
                parse_error = str(e)
        elif not chat.text:
            parse_error = "empty response text"

        row = {
            "idx": i,
            "prompt_file": pf.name,
            "run_id": chat.run_id,
            "status": chat.status,
            "duration_ms": chat.duration_ms,
            "usage": chat.usage,
            "parse_ok": parse_ok,
            "patches_extracted": patches_extracted,
            "tool_calls": chat.tool_calls,
            "error": chat.error or parse_error,
            "request_id": chat.request_id,
        }
        results.append(row)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    durations = [r["duration_ms"] for r in results]
    parse_ok_n = sum(1 for r in results if r["parse_ok"])
    total_in = sum(int(r["usage"].get("input_tokens") or 0) for r in results)
    total_out = sum(int(r["usage"].get("output_tokens") or 0) for r in results)
    cost_usd = (total_in * 5 + total_out * 30) / 1_000_000

    summary = {
        "n": len(results),
        "parse_success_rate": parse_ok_n / len(results) if results else 0.0,
        "p50_ms": _percentile(durations, 50),
        "p95_ms": _percentile(durations, 95),
        "max_ms": max(durations) if durations else 0,
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "cost_usd": round(cost_usd, 4),
        "tool_calls_total": sum(r["tool_calls"] for r in results),
        "errors": {},
    }
    for r in results:
        if r["error"]:
            key = r["error"][:80]
            summary["errors"][key] = summary["errors"].get(key, 0) + 1

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main() -> int:
    if _use_sandbox():
        return _reexec_in_sandbox(sys.argv)

    p = argparse.ArgumentParser()
    p.add_argument(
        "--prompts-dir",
        type=Path,
        default=REPO / "skillopt/scripts/smoke_optimizer_prompts",
    )
    p.add_argument(
        "--out",
        type=Path,
        default=REPO / "handoffs/skillopt-pilot/smoke_optimizer_results.json",
    )
    p.add_argument("--timeout", type=float, default=120.0)
    p.add_argument("--max-prompts", type=int, default=None, help="для dry-run")
    args = p.parse_args()

    summary = run_smoke(
        args.prompts_dir,
        args.out,
        timeout_s=args.timeout,
        max_prompts=args.max_prompts,
    )

    ok = (
        summary["parse_success_rate"] >= 0.95
        and summary["p95_ms"] <= 60_000
        and summary["tool_calls_total"] == 0
        and summary["cost_usd"] < 1.0
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
