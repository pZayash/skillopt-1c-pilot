#!/usr/bin/env python3
"""Собрать handoffs/skillopt-smoke/report.md из результатов smoke.sh."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def _usage_cost(usage: dict) -> str:
    inp = int(usage.get("input_tokens") or usage.get("inputTokens") or 0)
    out = int(usage.get("output_tokens") or usage.get("outputTokens") or 0)
    usd = inp * 0.50 / 1_000_000 + out * 2.50 / 1_000_000
    est = " (оценка)" if usage.get("estimated") else ""
    return f"${usd:.4f} (in={inp}, out={out}){est}"


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--report", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--python", required=True)
    p.add_argument("--sdk", required=True)
    p.add_argument("--mcp-code", required=True)
    p.add_argument("--step1", required=True)
    p.add_argument("--step2", required=True)
    p.add_argument("--step3-meta", required=True)
    p.add_argument("--step4", required=True)
    args = p.parse_args()

    meta = {}
    meta_path = Path(args.step3_meta)
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))

    usage = meta.get("usage") or {}
    cost = _usage_cost(usage) if usage else "n/a"

    body = f"""# SkillOpt smoke report

## Окружение
- Python: {args.python}
- cursor-sdk: {args.sdk}
- sandbox MCP probe HTTP: {args.mcp_code}
- Дата: {args.date}
- Запуск: `bash tools/sandbox/run.sh bash skillopt/scripts/smoke.sh`

## Шаг 1 — scorer positive
- Кейс: query-rule-0001
- Результат:

```json
{args.step1.strip()}
```

## Шаг 2 — scorer negative
- Результат:

```json
{args.step2.strip()}
```

## Шаг 3 — target rollout
- status: {meta.get("status", "n/a")}
- duration_ms: {meta.get("duration_ms", "n/a")}
- usage: `{json.dumps(usage, ensure_ascii=False)}`
- tool_calls_attempted: {meta.get("tool_calls_attempted", "n/a")}
- prediction (первые 1000 символов):

```
{(meta.get("prediction_preview") or "").strip()}
```

## Шаг 4 — end-to-end
- Результат:

```json
{args.step4.strip()}
```

## Грабли и фиксы
- MCP из sandbox: `host.docker.internal` + `run.sh --add-host`
- Scorer: BSL `|`, JSON `valid`; usage: `run.events()` + estimate если SDK молчит

## Стоимость
- {cost}
"""
    Path(args.report).write_text(body, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
