"""
SkillOpt optimizer backend: gpt-5.5 через Cursor Agent SDK.

Контракт chat_optimizer — как azure_openai.chat_optimizer.
Reflect-парсинг: XML <patch> + extract_patch (не JSON mode).
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv  # type: ignore

    load_dotenv()
except ImportError:
    pass

try:
    from skillopt.adapters.cursor_composer import (  # noqa: E402
        _estimate_usage,
        _event_to_dict,
        _import_sdk,
        _last_usage_from_events,
        _maybe_usage,
        _wait_with_timeout,
    )
except ImportError:
    from skillopt.envs.onec_query_rule._project_imports import cursor_composer as _load_composer

    _composer = _load_composer()
    _estimate_usage = _composer._estimate_usage
    _event_to_dict = _composer._event_to_dict
    _import_sdk = _composer._import_sdk
    _last_usage_from_events = _composer._last_usage_from_events
    _maybe_usage = _composer._maybe_usage
    _wait_with_timeout = _composer._wait_with_timeout

try:
    from skillopt.model.common import TokenTracker, tracker as _default_tracker  # noqa: E402
except ImportError:

    class TokenTracker:  # noqa: D106 — fallback для smoke без tools/skillopt на PYTHONPATH
        def __init__(self) -> None:
            self._lock = threading.Lock()
            self._data: dict[str, dict[str, int]] = {}

        def record(self, stage: str, prompt_tokens: int, completion_tokens: int) -> None:
            with self._lock:
                if stage not in self._data:
                    self._data[stage] = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
                entry = self._data[stage]
                entry["calls"] += 1
                entry["prompt_tokens"] += prompt_tokens
                entry["completion_tokens"] += completion_tokens

        def summary(self) -> dict[str, dict[str, int]]:
            with self._lock:
                out: dict[str, dict[str, int]] = {}
                total_prompt = total_completion = total_calls = 0
                for stage, entry in sorted(self._data.items()):
                    prompt_tokens = entry["prompt_tokens"]
                    completion_tokens = entry["completion_tokens"]
                    out[stage] = {
                        "calls": entry["calls"],
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": prompt_tokens + completion_tokens,
                    }
                    total_prompt += prompt_tokens
                    total_completion += completion_tokens
                    total_calls += entry["calls"]
                out["_total"] = {
                    "calls": total_calls,
                    "prompt_tokens": total_prompt,
                    "completion_tokens": total_completion,
                    "total_tokens": total_prompt + total_completion,
                }
                return out

        def reset(self) -> None:
            with self._lock:
                self._data.clear()

    _default_tracker = TokenTracker()

HOOK_PY = """\
#!/usr/bin/env python3
import json, sys
print(json.dumps({"permission": "deny", "agent_message": "cursor_chat: tools disabled"}))
sys.exit(0)
"""

PATCH_RE = re.compile(r"<patch\b[^>]*>.*?</patch>", re.DOTALL | re.IGNORECASE)
DEFAULT_MODEL_ID = "gpt-5.5"
DEFAULT_MODEL_PARAMS: dict[str, str] = {
    "reasoning": "medium",
    "context": "272k",
    "fast": "false",
}

_TIMEOUT_S = 120.0
_tracker = _default_tracker


class ParseError(ValueError):
    """Структурный экстрактор не смог разобрать <patch>."""


@dataclass
class ChatResult:
    text: str = ""
    status: str = "unknown"
    duration_ms: int = 0
    run_id: str | None = None
    events: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    tool_calls: int = 0
    error: str | None = None
    request_id: str | None = None


def configure_cursor_chat(*, timeout_s: float | None = None) -> None:
    global _TIMEOUT_S
    if timeout_s is not None:
        _TIMEOUT_S = float(timeout_s)
        os.environ["CURSOR_CHAT_TIMEOUT_S"] = str(_TIMEOUT_S)


def get_token_summary() -> dict:
    return _tracker.summary()


def reset_token_tracker() -> None:
    _tracker.reset()


def _bash_for_subprocess() -> str:
    if platform.system() == "Windows":
        for cand in (
            os.environ.get("BASH", "").strip(),
            "C:/Program Files/Git/usr/bin/bash.exe",
            "C:/Program Files/Git/bin/bash.exe",
            "/usr/bin/bash",
        ):
            if cand and Path(cand).is_file():
                return cand
        return "bash"
    for cand in (os.environ.get("BASH", "").strip(), "/usr/bin/bash"):
        if cand and Path(cand).is_file():
            return cand
    return "bash"


def _repo_root() -> Path:
    """UNF-репо: tools/sandbox/run.sh или skillopt/adapters/cursor_composer.py."""
    here = Path(__file__).resolve()
    for parent in [here, *here.parents]:
        if (parent / "tools" / "sandbox" / "run.sh").is_file():
            return parent
        if (parent / "skillopt" / "adapters" / "cursor_composer.py").is_file():
            return parent
    return here.parents[2]


def _isolated_cwd() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="skillopt-opt-"))
    hooks = tmp / ".cursor" / "hooks"
    hooks.mkdir(parents=True)
    script = hooks / "deny_all_tools.py"
    script.write_text(HOOK_PY, encoding="utf-8")
    cfg = {"hooks": {"preToolUse": [{"command": f'python "{script.as_posix()}"'}]}}
    (tmp / ".cursor" / "hooks.json").write_text(json.dumps(cfg), encoding="utf-8")
    return tmp


def _model_selection(sdk: Any, model_id: str, model_params: dict[str, str]) -> Any:
    ModelSelection = getattr(sdk, "ModelSelection", None)
    ModelParameterValue = getattr(sdk, "ModelParameterValue", None)
    params = [{"id": k, "value": v} for k, v in model_params.items()]
    if ModelSelection is not None and ModelParameterValue is not None:
        return ModelSelection(
            id=model_id,
            params=[ModelParameterValue(id=p["id"], value=p["value"]) for p in params],
        )
    return {"id": model_id, "params": params}


def _count_tool_calls(events: list[dict]) -> int:
    n = 0
    for evt in events:
        d = evt if isinstance(evt, dict) else _event_to_dict(evt)
        t = str(d.get("type") or "")
        iu = d.get("interaction_update") or {}
        iu_type = str(iu.get("type") if isinstance(iu, dict) else getattr(iu, "type", "") or "")
        blob = (t + " " + iu_type).lower()
        if "tool_call" in blob and "started" in blob:
            n += 1
    return n


def _request_id_from_exc(exc: BaseException) -> str | None:
    rid = getattr(exc, "request_id", None)
    if rid:
        return str(rid)
    cause = getattr(exc, "__cause__", None)
    return _request_id_from_exc(cause) if cause else None


def _usage_for_skillopt(usage: dict) -> dict[str, int]:
    inp = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    out = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    result = {
        "prompt_tokens": inp,
        "completion_tokens": out,
        "total_tokens": inp + out,
    }
    if usage.get("estimated"):
        result["_usage_quality"] = "estimated"
    return result


def _chat_impl(
    system: str,
    user: str,
    *,
    api_key: str | None,
    timeout_s: float,
    model_id: str,
    model_params: dict[str, str],
    setting_sources: list[str] | None,
    cwd: Path | None,
) -> ChatResult:
    sdk = _import_sdk()
    Agent = sdk.Agent
    LocalAgentOptions = getattr(sdk, "LocalAgentOptions", None)
    CursorAgentError = getattr(sdk, "CursorAgentError", Exception)

    key = api_key or os.environ.get("CURSOR_API_KEY")
    if not key:
        return ChatResult(status="error", error="CURSOR_API_KEY не задан")

    prompt = (
        f"<system>\n{system.strip()}\n</system>\n\n"
        f"<user>\n{user.strip()}\n</user>"
    )
    model = _model_selection(sdk, model_id, model_params)
    started = time.time()
    tmp = cwd if cwd is not None else _isolated_cwd()
    own_tmp = cwd is None

    try:
        sources = [] if setting_sources is None else list(setting_sources)
        if LocalAgentOptions is not None:
            local_opts = LocalAgentOptions(cwd=str(tmp), setting_sources=sources)
        else:
            local_opts = {"cwd": str(tmp), "setting_sources": sources}

        with Agent.create(api_key=key, model=model, local=local_opts) as agent:  # type: ignore[attr-defined]
            run = agent.send(prompt)
            run_id = getattr(run, "id", None) or getattr(run, "run_id", None)

            events: list[dict] = []
            usage: dict = {}
            event_iter = run.events() if hasattr(run, "events") else run.stream()
            try:
                for evt in event_iter:
                    events.append(_event_to_dict(evt))
                    u = _maybe_usage(evt)
                    if u:
                        usage = u
            except Exception as stream_err:  # noqa: BLE001
                events.append({"_stream_error": str(stream_err)})

            result = _wait_with_timeout(run, timeout_s)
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

            return ChatResult(
                text=text,
                status=str(status),
                duration_ms=duration_ms,
                run_id=str(run_id) if run_id else None,
                events=events,
                usage=usage,
                tool_calls=_count_tool_calls(events),
            )

    except TimeoutError as e:
        return ChatResult(
            status="timeout",
            duration_ms=int((time.time() - started) * 1000),
            error=str(e),
        )
    except CursorAgentError as e:  # type: ignore[misc]
        rid = _request_id_from_exc(e)
        if rid:
            print(f"CursorAgentError request_id={rid}", file=sys.stderr)
        return ChatResult(
            status="error",
            duration_ms=int((time.time() - started) * 1000),
            error=str(e),
            request_id=rid,
        )
    except Exception as e:  # noqa: BLE001
        return ChatResult(
            status="error",
            duration_ms=int((time.time() - started) * 1000),
            error=str(e),
            request_id=_request_id_from_exc(e),
        )
    finally:
        if own_tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def _sandbox_chat(
    system: str,
    user: str,
    *,
    timeout_s: float,
    model_id: str,
    model_params: dict[str, str],
) -> ChatResult:
    """Один вызов через Docker sandbox (Windows host)."""
    repo = _repo_root()
    run_sh = repo / "tools" / "sandbox" / "run.sh"
    tmp_dir = repo / "tmp" / "skillopt-cursor-chat"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:12]
    payload_path = tmp_dir / f"{token}.in.json"
    out_path = tmp_dir / f"{token}.out.json"
    payload = {
        "system": system,
        "user": user,
        "timeout_s": timeout_s,
        "model_id": model_id,
        "model_params": model_params,
    }
    payload_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    bash = _bash_for_subprocess()
    in_arg = f"/workspace/tmp/skillopt-cursor-chat/{token}.in.json"
    out_arg = f"/workspace/tmp/skillopt-cursor-chat/{token}.out.json"
    cmd = (
        "export SKILLOPT_CURSOR_CHAT_IN_SANDBOX=1 PYTHONUTF8=1 PYTHONPATH=/workspace && "
        "python -m pip install -q cursor-sdk python-dotenv 2>/dev/null; "
        f"python skillopt/scripts/sandbox_cursor_chat_one.py "
        f"--payload-file {in_arg} --out {out_arg}"
    )
    try:
        proc = subprocess.run(
            [bash, str(run_sh), "bash", "-c", cmd],
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=timeout_s + 120,
            encoding="utf-8",
        )
        if not out_path.is_file():
            err = (proc.stderr or proc.stdout or "sandbox chat failed")[:500]
            return ChatResult(status="error", error=err)
        data = json.loads(out_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, subprocess.TimeoutExpired, OSError) as e:
        return ChatResult(status="error", error=str(e)[:500])
    finally:
        for p in (payload_path, out_path):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    return ChatResult(
        text=data.get("text", ""),
        status=data.get("status", "error"),
        duration_ms=int(data.get("duration_ms") or 0),
        run_id=data.get("run_id"),
        usage=data.get("usage") or {},
        tool_calls=int(data.get("tool_calls") or 0),
        error=data.get("error"),
        request_id=data.get("request_id"),
    )


def chat_gpt55(
    system: str,
    user: str,
    *,
    api_key: str | None = None,
    timeout_s: float | None = None,
    model_id: str = DEFAULT_MODEL_ID,
    model_params: dict[str, str] | None = None,
    setting_sources: list[str] | None = None,
    cwd: Path | None = None,
) -> ChatResult:
    """system+user → assistant text + events (Cursor SDK local agent)."""
    t = float(timeout_s if timeout_s is not None else _TIMEOUT_S)
    params = dict(DEFAULT_MODEL_PARAMS)
    if model_params:
        params.update(model_params)

    if os.environ.get("SKILLOPT_CURSOR_CHAT_IN_SANDBOX"):
        return _chat_impl(
            system, user,
            api_key=api_key, timeout_s=t, model_id=model_id,
            model_params=params, setting_sources=setting_sources, cwd=cwd,
        )

    if platform.system() == "Windows" and os.environ.get("SKILLOPT_FORCE_HOST_CURSOR_CHAT", "").lower() not in (
        "1", "true", "yes",
    ):
        return _sandbox_chat(system, user, timeout_s=t, model_id=model_id, model_params=params)

    return _chat_impl(
        system, user,
        api_key=api_key, timeout_s=t, model_id=model_id,
        model_params=params, setting_sources=setting_sources, cwd=cwd,
    )


def chat(
    messages: list[dict],
    *,
    model: str = DEFAULT_MODEL_ID,
    **kwargs: Any,
) -> dict:
    """OpenAI-style messages → {text, usage, raw}."""
    system_parts: list[str] = []
    user_parts: list[str] = []
    for msg in messages:
        role = str(msg.get("role", "user"))
        content = str(msg.get("content", ""))
        if role == "system":
            system_parts.append(content)
        elif role == "user":
            user_parts.append(content)
        elif role == "assistant":
            user_parts.append(f"[assistant]\n{content}")
    system = "\n\n".join(system_parts)
    user = "\n\n".join(user_parts)
    model_params = dict(kwargs.get("model_params") or {})
    reasoning = kwargs.get("reasoning_effort")
    if reasoning:
        model_params["reasoning"] = str(reasoning).strip().lower()
    raw = chat_gpt55(
        system, user,
        model_id=model,
        model_params=model_params or None,
        timeout_s=kwargs.get("timeout_s"),
        setting_sources=kwargs.get("setting_sources"),
        cwd=kwargs.get("cwd"),
    )
    usage = _usage_for_skillopt(raw.usage)
    return {"text": raw.text, "usage": usage, "raw": raw}


def chat_optimizer(
    system: str,
    user: str,
    max_completion_tokens: int = 16384,  # noqa: ARG001
    retries: int = 5,
    stage: str = "optimizer",
    reasoning_effort: str | None = None,
    timeout: int | None = None,
) -> tuple[str, dict]:
    """SkillOpt optimizer entry — (response_text, usage_dict)."""
    params = dict(DEFAULT_MODEL_PARAMS)
    if reasoning_effort:
        params["reasoning"] = str(reasoning_effort).strip().lower()
    timeout_s = float(timeout if timeout is not None else _TIMEOUT_S)
    last_error = ""
    for attempt in range(max(1, retries)):
        raw = chat_gpt55(system, user, timeout_s=timeout_s, model_params=params)
        if raw.status in ("finished", "completed", "ok") and raw.text:
            usage = _usage_for_skillopt(raw.usage)
            _tracker.record(stage, usage["prompt_tokens"], usage["completion_tokens"])
            return raw.text, usage
        last_error = raw.error or f"status={raw.status}"
        if attempt + 1 < retries:
            time.sleep(min(2 ** attempt, 30))
    raise RuntimeError(f"cursor_chat optimizer failed after {retries} tries: {last_error}")


def chat_optimizer_messages(
    messages: list[dict[str, Any]],
    max_completion_tokens: int = 16384,
    retries: int = 5,
    stage: str = "optimizer",
    reasoning_effort: str | None = None,
    *,
    tools: list[dict[str, Any]] | None = None,  # noqa: ARG001
    tool_choice: str | dict[str, Any] | None = None,  # noqa: ARG001
    return_message: bool = False,
    timeout: int | None = None,
) -> tuple[Any, dict]:
    if tools:
        raise NotImplementedError("cursor_chat does not support tools")
    payload = chat(messages, model=DEFAULT_MODEL_ID, reasoning_effort=reasoning_effort, timeout_s=timeout)
    text = payload["text"]
    usage = payload["usage"]
    if return_message:
        return {"role": "assistant", "content": text}, usage
    return text, usage


# ── XML patch ─────────────────────────────────────────────────────────────


def _text_outside_patch(raw: str, patch_span: tuple[int, int]) -> str:
    before = raw[: patch_span[0]].strip()
    after = raw[patch_span[1] :].strip()
    return (before + "\n" + after).strip()


def _elem_text(parent: ET.Element, tag: str) -> str:
    el = parent.find(tag)
    if el is None:
        return ""
    return (el.text or "").strip()


def extract_patch(text: str) -> dict | None:
    if not text or not text.strip():
        raise ParseError("empty response")
    matches = list(PATCH_RE.finditer(text))
    if not matches:
        raise ParseError("no <patch> block")
    if len(matches) > 1:
        raise ParseError(f"expected 1 <patch>, found {len(matches)}")
    m = matches[0]
    outside = _text_outside_patch(text, m.span())
    if outside:
        preview = outside[:200].replace("\n", " ")
        print(f"extract_patch: warning — text outside <patch>: {preview!r}", file=sys.stderr)
    xml_blob = m.group(0)
    if "<![CDATA[" in xml_blob and "]]>" not in xml_blob:
        raise ParseError("unclosed CDATA in <patch>")
    try:
        root = ET.fromstring(xml_blob)
    except ET.ParseError as e:
        raise ParseError(f"XML parse error: {e}") from e
    if root.tag.lower() != "patch":
        raise ParseError(f"root tag must be patch, got {root.tag}")
    edits_el = root.find("edits")
    if edits_el is None:
        raise ParseError("missing <edits>")
    edits: list[dict] = []
    for edit_el in edits_el.findall("edit"):
        old_el = edit_el.find("old")
        new_el = edit_el.find("new")
        edits.append(
            {
                "op": _elem_text(edit_el, "op"),
                "where": _elem_text(edit_el, "where"),
                "old": (old_el.text or "") if old_el is not None else "",
                "new": (new_el.text or "") if new_el is not None else "",
                "why": _elem_text(edit_el, "why"),
            }
        )
    if not edits:
        raise ParseError("no <edit> children")
    return {
        "source_type": _elem_text(root, "source_type") or "failure",
        "edits": edits,
    }


def patch_xml_to_skillopt(parsed: dict, *, batch_size: int = 0) -> dict:
    """XML extract → dict для SkillOpt reflect (patch.edits)."""
    skill_edits: list[dict] = []
    reasons: list[str] = []
    for e in parsed.get("edits", []):
        op = (e.get("op") or "append").strip().lower()
        why = (e.get("why") or "").strip()
        if why:
            reasons.append(why)
        if op == "replace":
            skill_edits.append(
                {
                    "op": "replace",
                    "target": (e.get("old") or e.get("where") or "").strip(),
                    "content": (e.get("new") or "").strip(),
                }
            )
        elif op == "insert_after":
            skill_edits.append(
                {
                    "op": "insert_after",
                    "target": (e.get("where") or "").strip(),
                    "content": (e.get("new") or "").strip(),
                }
            )
        else:
            skill_edits.append({"op": "append", "content": (e.get("new") or "").strip()})
    out: dict[str, Any] = {
        "source_type": parsed.get("source_type", "failure"),
        "patch": {
            "reasoning": "; ".join(reasons) or "reflect XML patch",
            "edits": skill_edits,
        },
    }
    if batch_size:
        out["batch_size"] = batch_size
    return out
