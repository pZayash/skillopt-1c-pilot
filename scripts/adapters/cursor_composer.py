"""
Target-адаптер SkillOpt: Cursor Composer-2.5 standard tier.

Контракт — см. docs/ai/skillopt-датасеты.md «Target = Composer-2.5».
Запускается на хосте в venv (НЕ через tools/sandbox).

Установка:
    python -m venv .venv-skillopt
    .venv-skillopt\\Scripts\\activate
    pip install cursor-sdk python-dotenv

Smoke:
    python -m skillopt.adapters.cursor_composer \\
        --skill-file .cursor/skills/1c-query-rule/SKILL.md \\
        --task "Напиши запрос: остатки товаров на складе на дату"
"""

from __future__ import annotations

import argparse
import importlib.metadata as md
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv()
except ImportError:
    pass  # .env подхватится через прямой os.environ


# ---------- preToolUse hook: блокирует все tool calls ----------

HOOK_PY = '''\
#!/usr/bin/env python3
"""preToolUse hook для SkillOpt rollout: deny all."""
import json, sys
print(json.dumps({"permission": "deny", "agent_message": "rollout: tools disabled"}))
sys.exit(0)
'''


def _hooks_config(cwd: Path) -> dict:
    hook_path = (cwd / ".cursor" / "hooks" / "deny_all_tools.py").as_posix()
    return {
        "hooks": {
            "preToolUse": [{"command": f'python "{hook_path}"'}]
        }
    }


@contextmanager
def isolated_cwd() -> Iterator[Path]:
    """
    Чистый временный cwd с .cursor/hooks.json (deny-all-tools).
    Никаких .cursor/skills, .cursor/rules, AGENTS.md — anti-паритет.
    """
    tmp = Path(tempfile.mkdtemp(prefix="skillopt-rollout-"))
    try:
        hooks_dir = tmp / ".cursor" / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "deny_all_tools.py").write_text(HOOK_PY, encoding="utf-8")
        cfg = json.dumps(_hooks_config(tmp), ensure_ascii=False)
        (tmp / ".cursor" / "hooks.json").write_text(cfg, encoding="utf-8")
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- Prompt ----------

def build_prompt(skill_text: str, task_input: str) -> str:
    """system-role у Cursor SDK нет — клеим в один user-блок."""
    return (
        "<skill>\n"
        f"{skill_text.strip()}\n"
        "</skill>\n\n"
        "<task>\n"
        f"{task_input.strip()}\n"
        "</task>\n"
        "\n"
        "Верни только результат, без обвязки. Tools отключены."
    )


# ---------- Результат ----------

@dataclass
class RolloutResult:
    text: str = ""
    status: str = "unknown"
    duration_ms: int = 0
    events: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    model: dict = field(default_factory=dict)
    error: str | None = None
    fail_reason: str | None = None


# ---------- SDK helpers ----------

def _import_sdk():
    try:
        import cursor_sdk  # type: ignore
        return cursor_sdk
    except ImportError as e:
        raise ImportError(
            "cursor_sdk не установлен. pip install cursor-sdk в активном venv"
        ) from e


def _sdk_version() -> str:
    try:
        return md.version("cursor-sdk")
    except Exception:  # noqa: BLE001
        return "unknown"


def _event_to_dict(evt: Any) -> dict:
    if isinstance(evt, dict):
        return evt
    if hasattr(evt, "model_dump"):
        return evt.model_dump()
    if hasattr(evt, "to_dict"):
        return evt.to_dict()
    if hasattr(evt, "__dict__"):
        return {k: v for k, v in vars(evt).items() if not k.startswith("_")}
    return {"repr": repr(evt)}


def _normalize_usage(raw: Any) -> dict:
    """inputTokens/outputTokens (SDK) → input_tokens/output_tokens (SkillOpt)."""
    if raw is None:
        return {}
    data = dict(raw) if not isinstance(raw, dict) else raw
    aliases = {
        "inputTokens": "input_tokens",
        "outputTokens": "output_tokens",
        "cacheReadTokens": "cache_read_tokens",
        "cacheWriteTokens": "cache_write_tokens",
    }
    out: dict[str, Any] = {}
    for key, val in data.items():
        out[aliases.get(key, key)] = val
    return out


def _usage_from_turn_ended(obj: Any) -> dict | None:
    """TurnEndedUpdate: type=turn-ended, usage={inputTokens, outputTokens, ...}."""
    if obj is None:
        return None
    d = _event_to_dict(obj)
    t = str(d.get("type") or "")
    if t != "turn-ended" and not ("turn" in t.lower() and "end" in t.lower()):
        return None
    u = d.get("usage")
    return _normalize_usage(u) if u else None


def _maybe_usage(evt: Any) -> dict | None:
    """
    RunStreamEvent несёт usage во вложенном interaction_update (turn-ended),
    не на верхнем уровне события.
    """
    iu = getattr(evt, "interaction_update", None)
    if iu is None:
        d = _event_to_dict(evt)
        iu = d.get("interaction_update")
    if iu is not None:
        found = _usage_from_turn_ended(iu)
        if found:
            return found
    return _usage_from_turn_ended(evt)


def _estimate_usage(prompt: str, response: str) -> dict:
    """
    Fallback: local Composer через cursor-sdk 0.1.x часто не шлёт usage в stream.
    Грубая оценка ~4 символа/токен — только для бюджета эпохи, не для billing.
    """
    return {
        "input_tokens": max(1, len(prompt) // 4),
        "output_tokens": max(1, len(response) // 4),
        "estimated": True,
    }


def _last_usage_from_events(events: list[dict]) -> dict:
    for evt in reversed(events):
        iu = evt.get("interaction_update")
        if isinstance(iu, dict):
            found = _usage_from_turn_ended(iu)
            if found:
                return found
        found = _usage_from_turn_ended(evt)
        if found:
            return found
    return {}


def _wait_with_timeout(run: Any, timeout_s: float) -> Any:
    """Python SDK timeout не имеет — обёртка через поток + run.cancel()."""
    box: dict[str, Any] = {}

    def runner() -> None:
        try:
            box["result"] = run.wait()
        except Exception as e:  # noqa: BLE001
            box["error"] = e

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        try:
            run.cancel()
        except Exception:  # noqa: BLE001
            pass
        raise TimeoutError(f"rollout timeout > {timeout_s}s")
    if "error" in box:
        raise box["error"]
    return box["result"]


# ---------- Model selection (standard Composer, не fast) ----------
# Как tools/business-info-generator/src/model.ts — без fast tier в SkillOpt.

STANDARD_COMPOSER_MODEL = "composer-2.5"
FAST_COMPOSER_MODEL = "composer-2.5-fast"
FAST_PARAM = "fast"

# Alias/id, которые в SDK часто маршрутизируются в fast по умолчанию.
_COMPOSER_ALIASES_TO_STANDARD = frozenset({
    "composer-latest",
    "composer",
    "composer-2-5",
    FAST_COMPOSER_MODEL,
})


def _is_composer_family(model_id: str) -> bool:
    return model_id == STANDARD_COMPOSER_MODEL or model_id in _COMPOSER_ALIASES_TO_STANDARD


def resolve_model_id(override: str | None = None) -> str:
    """CURSOR_MODEL / override → canonical id; alias composer* → composer-2.5."""
    raw = (override or os.environ.get("CURSOR_MODEL") or STANDARD_COMPOSER_MODEL).strip()
    if raw in _COMPOSER_ALIASES_TO_STANDARD:
        if raw != STANDARD_COMPOSER_MODEL:
            print(
                f"Модель «{raw}» → {STANDARD_COMPOSER_MODEL} + fast=false",
                file=sys.stderr,
            )
        return STANDARD_COMPOSER_MODEL
    return raw


def _standard_composer_selection(canonical_id: str) -> dict:
    return {"id": canonical_id, "params": [{"id": FAST_PARAM, "value": "false"}]}


def _variant_looks_fast(variant: Any) -> bool:
    params = getattr(variant, "params", None) or []
    for p in params:
        pid = getattr(p, "id", None) or (p.get("id") if isinstance(p, dict) else None)
        val = getattr(p, "value", None) or (p.get("value") if isinstance(p, dict) else None)
        if pid == FAST_PARAM and str(val).lower() in ("true", "1", "on"):
            return True
    display = (getattr(variant, "display_name", None) or "").lower()
    return "fast" in display


def build_model_selection(api_key: str, model_id: str | None = None) -> dict:
    """
    ModelSelection для SDK: Composer — только standard tier (fast=false).
    Без params SDK по умолчанию берёт fast=true (×6 дороже).
    """
    resolved = resolve_model_id(model_id)

    if not _is_composer_family(resolved):
        return {"id": resolved}

    try:
        Cursor = _import_sdk().Cursor
        models = Cursor.models.list(api_key=api_key)
        item = next(
            (
                m
                for m in models
                if m.id == resolved or resolved in (getattr(m, "aliases", None) or [])
            ),
            None,
        )
        if item is None:
            sel = _standard_composer_selection(STANDARD_COMPOSER_MODEL)
        elif _is_composer_family(item.id) or _is_composer_family(resolved):
            sel = _standard_composer_selection(item.id)
        else:
            variants = getattr(item, "variants", None) or []
            if not variants:
                return {"id": item.id}
            standard = next((v for v in variants if not _variant_looks_fast(v)), variants[-1])
            params = getattr(standard, "params", None) or []
            if params:
                sel = {
                    "id": item.id,
                    "params": [
                        {"id": getattr(p, "id", p["id"]), "value": getattr(p, "value", p["value"])}
                        for p in params
                    ],
                }
            else:
                sel = {"id": item.id}
    except Exception:  # noqa: BLE001
        sel = _standard_composer_selection(STANDARD_COMPOSER_MODEL)

    print(f"SDK tier: standard → {json.dumps(sel, ensure_ascii=False)}", file=sys.stderr)
    return sel


# ---------- Target ----------

class CursorComposerTarget:
    """Target-модель: Cursor Composer 2.5 standard tier (fast tier запрещён)."""

    def __init__(
        self,
        api_key: str | None = None,
        model_id: str | None = None,
        timeout_s: float = 120.0,
    ) -> None:
        self.api_key = api_key or os.environ.get("CURSOR_API_KEY")
        if not self.api_key:
            raise RuntimeError("CURSOR_API_KEY не задан (env или конструктор)")
        self.timeout_s = timeout_s
        self._model_selection = build_model_selection(self.api_key, model_id)
        self.model_id = self._model_selection["id"]

    def model_selection(self) -> dict:
        return dict(self._model_selection)

    def rollout(self, skill_text: str, task_input: str) -> RolloutResult:
        sdk = _import_sdk()
        Agent = sdk.Agent
        LocalAgentOptions = getattr(sdk, "LocalAgentOptions", None)

        prompt = build_prompt(skill_text, task_input)
        started = time.time()

        try:
            with isolated_cwd() as cwd:
                local_opts: Any
                if LocalAgentOptions is not None:
                    local_opts = LocalAgentOptions(
                        cwd=str(cwd),
                        setting_sources=["project"],
                    )
                else:
                    local_opts = {"cwd": str(cwd), "setting_sources": ["project"]}

                with Agent.create(  # type: ignore[attr-defined]
                    api_key=self.api_key,
                    model=self.model_selection(),
                    local=local_opts,
                ) as agent:
                    run = agent.send(prompt)

                    events: list[dict] = []
                    usage: dict = {}

                    # run.stream() = только SDKMessage; usage в RunStreamEvent.interaction_update
                    event_iter = run.events() if hasattr(run, "events") else run.stream()
                    try:
                        for evt in event_iter:
                            events.append(_event_to_dict(evt))
                            u = _maybe_usage(evt)
                            if u:
                                usage = u
                    except Exception as e:  # noqa: BLE001
                        events.append({"_stream_error": str(e)})

                    result = _wait_with_timeout(run, self.timeout_s)
                    text = (getattr(result, "result", "") or "").strip()
                    status = getattr(result, "status", "unknown")
                    if not usage:
                        usage = _last_usage_from_events(events)
                    if not usage and text:
                        usage = _estimate_usage(prompt, text)
                    duration_ms = int((time.time() - started) * 1000)
                    sdk_duration = getattr(result, "duration_ms", None)
                    if sdk_duration is not None:
                        try:
                            duration_ms = int(sdk_duration)
                        except (TypeError, ValueError):
                            pass

                    return RolloutResult(
                        text=text,
                        status=status,
                        duration_ms=duration_ms,
                        events=events,
                        usage=usage,
                        model={
                            "id": self.model_id,
                            "params": self.model_selection()["params"],
                            "sdk_version": _sdk_version(),
                        },
                    )

        except TimeoutError as e:
            return RolloutResult(
                status="timeout",
                duration_ms=int((time.time() - started) * 1000),
                error=str(e),
                fail_reason=f"timeout > {self.timeout_s}s",
                model={"id": self.model_id, "sdk_version": _sdk_version()},
            )
        except Exception as e:  # noqa: BLE001
            return RolloutResult(
                status="error",
                duration_ms=int((time.time() - started) * 1000),
                error=str(e),
                fail_reason=f"exception: {e}",
                model={"id": self.model_id, "sdk_version": _sdk_version()},
            )


# ---------- CLI smoke ----------

def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--skill-file", type=Path, required=True)
    p.add_argument("--task", type=str, required=True)
    p.add_argument("--timeout", type=float, default=120.0)
    p.add_argument(
        "--model",
        type=str,
        default=None,
        help=f"id модели (alias composer* → {STANDARD_COMPOSER_MODEL} + fast=false)",
    )
    args = p.parse_args()

    target = CursorComposerTarget(timeout_s=args.timeout, model_id=args.model)
    skill = args.skill_file.read_text(encoding="utf-8")
    res = target.rollout(skill, args.task)

    summary = {
        "status": res.status,
        "duration_ms": res.duration_ms,
        "usage": res.usage,
        "model": res.model,
        "error": res.error,
        "events_count": len(res.events),
        "text_chars": len(res.text),
        "text_preview": res.text[:500],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if res.status in ("finished", "completed", "ok") else 1


if __name__ == "__main__":
    sys.exit(main())
