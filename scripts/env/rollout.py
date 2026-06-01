"""Rollout: Cursor Composer + validate_query_post scorer."""

from __future__ import annotations

import json
import os
import platform
import subprocess
import time
import traceback
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from skillopt.envs.onec_query_rule._project_imports import cursor_composer, query_rule_scorer, repo_root


@dataclass
class _RolloutPayload:
    text: str = ""
    status: str = "unknown"
    duration_ms: int = 0
    usage: dict | None = None
    model: dict | None = None
    error: str | None = None
    fail_reason: str | None = None
    events_count: int = 0


def _bash_for_subprocess() -> str:
    """Windows venv python: «bash» в PATH часто ломается; WSL — /usr/bin/bash."""
    for cand in (
        os.environ.get("BASH", "").strip(),
        "/usr/bin/bash",
        "C:/Program Files/Git/usr/bin/bash.exe",
        "C:/Program Files/Git/bin/bash.exe",
    ):
        if cand and Path(cand).is_file():
            return cand
    return "bash"


def _use_sandbox_rollout() -> bool:
    """Composer SDK на Windows-хосте даёт WinError 10038; в sandbox — ок."""
    if os.environ.get("SKILLOPT_FORCE_HOST_ROLLOUT", "").lower() in ("1", "true", "yes"):
        return False
    if os.environ.get("SKILLOPT_SANDBOX_ROLLOUT", "").lower() in ("1", "true", "yes"):
        return True
    if Path("/.dockerenv").is_file():
        return False
    return platform.system() == "Windows"


def _rollout_via_sandbox(
    skill_content: str,
    task_input: str,
    *,
    exec_timeout: float,
) -> _RolloutPayload:
    root = repo_root()
    tmp = root / "tmp" / "skillopt_rollout"
    tmp.mkdir(parents=True, exist_ok=True)
    uid = uuid.uuid4().hex[:10]
    skill_f = tmp / f"skill_{uid}.md"
    task_f = tmp / f"task_{uid}.txt"
    out_f = tmp / f"out_{uid}.json"
    skill_f.write_text(skill_content, encoding="utf-8")
    task_f.write_text(task_input, encoding="utf-8")

    cmd = [
        _bash_for_subprocess(),
        "tools/sandbox/run.sh",
        "python",
        "skillopt/scripts/sandbox_rollout_one.py",
        "--skill-file",
        skill_f.relative_to(root).as_posix(),
        "--task-file",
        task_f.relative_to(root).as_posix(),
        "--out",
        out_f.relative_to(root).as_posix(),
        "--timeout",
        str(exec_timeout),
    ]
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    proc = subprocess.run(
        cmd,
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=exec_timeout + 120,
    )
    if not out_f.is_file():
        return _RolloutPayload(
            status="error",
            fail_reason=f"sandbox rollout failed: exit={proc.returncode} stderr={proc.stderr[:500]}",
        )
    data = json.loads(out_f.read_text(encoding="utf-8"))
    return _RolloutPayload(
        text=str(data.get("text") or ""),
        status=str(data.get("status") or "unknown"),
        duration_ms=int(data.get("duration_ms") or 0),
        usage=dict(data.get("usage") or {}),
        model=dict(data.get("model") or {}),
        error=data.get("error"),
        fail_reason=data.get("fail_reason"),
        events_count=int(data.get("events_count") or 0),
    )


def process_one(
    item: dict,
    out_root: str,
    skill_content: str,
    *,
    exec_timeout: float = 180.0,
    validate_timeout: float = 30.0,
) -> dict:
    """Один кейс: Composer → извлечь запрос → MCP validate → метрики SkillOpt."""
    composer_mod = cursor_composer()
    scorer_mod = query_rule_scorer()

    item_id = str(item["id"])
    task_input = str(item.get("input") or "").strip()
    ground_truth = str(item.get("ground_truth") or "")

    result: dict[str, Any] = {
        "id": item_id,
        "task_description": task_input,
        "task_type": "1c-query",
        "hard": 0,
        "soft": 0.0,
        "predicted_answer": "",
        "response": "",
        "fail_reason": "",
        "agent_ok": False,
        "n_turns": 0,
        "usage": {},
        "gold_query_preview": ground_truth[:400] if ground_truth else "",
    }

    try:
        pred_dir = os.path.join(out_root, "predictions", item_id)
        os.makedirs(pred_dir, exist_ok=True)

        if _use_sandbox_rollout():
            rollout = _rollout_via_sandbox(
                skill_content, task_input, exec_timeout=exec_timeout
            )
        else:
            target = composer_mod.CursorComposerTarget(timeout_s=exec_timeout)
            host_rollout = target.rollout(skill_text=skill_content, task_input=task_input)
            rollout = _RolloutPayload(
                text=host_rollout.text,
                status=host_rollout.status,
                duration_ms=host_rollout.duration_ms,
                usage=host_rollout.usage,
                model=host_rollout.model,
                error=host_rollout.error,
                fail_reason=host_rollout.fail_reason,
                events_count=len(host_rollout.events),
            )

        response = (rollout.text or "").strip()
        result["response"] = response
        result["usage"] = dict(rollout.usage or {})
        result["n_turns"] = 1
        result["agent_ok"] = rollout.status in ("finished", "completed", "ok") and bool(response)

        prompt = composer_mod.build_prompt(skill_content, task_input)
        with open(os.path.join(pred_dir, "target_system_prompt.txt"), "w", encoding="utf-8") as f:
            f.write("<skill>…</skill> block (see user prompt)\n")
        with open(os.path.join(pred_dir, "target_user_prompt.txt"), "w", encoding="utf-8") as f:
            f.write(prompt)

        conversation: list[dict] = [
            {"role": "user", "content": prompt},
            {"type": "message", "turn": 1, "content": response},
        ]
        if rollout.fail_reason:
            conversation.append({"role": "system", "content": f"[rollout] {rollout.fail_reason}"})

        score_res = scorer_mod.evaluate(
            response,
            ground_truth=ground_truth or None,
            timeout_s=validate_timeout,
        )
        extracted = scorer_mod.extract_query_text(response)
        if hasattr(scorer_mod, "_normalize_query_continuations"):
            extracted = scorer_mod._normalize_query_continuations(extracted)
        result["predicted_answer"] = extracted
        result["soft"] = float(score_res.score)
        result["hard"] = int(score_res.score >= 1.0)

        eval_detail = (
            "[EVALUATION RESULT]\n"
            f"Task: {task_input[:500]}\n"
            f"Composer status: {rollout.status}\n"
            f"validate_query_post score: {score_res.score}\n"
            f"Extracted query preview:\n{extracted[:1500]}\n"
        )
        if score_res.fail_reason:
            eval_detail += f"Failure: {score_res.fail_reason}\n"
            result["fail_reason"] = score_res.fail_reason
        elif not result["agent_ok"]:
            result["fail_reason"] = rollout.fail_reason or f"bad status: {rollout.status}"
        elif result["hard"] < 1:
            result["fail_reason"] = "validate_query_post score < 1.0"

        conversation.append({"role": "system", "content": eval_detail})
        with open(os.path.join(pred_dir, "conversation.json"), "w", encoding="utf-8") as f:
            json.dump(conversation, f, ensure_ascii=False, indent=2)

        meta_path = os.path.join(pred_dir, "rollout_meta.json")
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "model": rollout.model,
                    "duration_ms": rollout.duration_ms,
                    "events_count": rollout.events_count,
                    "sandbox_rollout": _use_sandbox_rollout(),
                },
                f,
                ensure_ascii=False,
                indent=2,
            )

    except Exception as e:  # noqa: BLE001
        result["fail_reason"] = f"error: {e}"
        result["traceback"] = traceback.format_exc()[-2000:]

    return result


def run_batch(
    items: list[dict],
    out_root: str,
    skill_content: str,
    *,
    workers: int = 2,
    exec_timeout: float = 180.0,
    validate_timeout: float = 30.0,
    task_timeout: int = 600,
) -> list[dict]:
    """Параллельный rollout с resume через results.jsonl."""
    task_timeout = max(int(task_timeout), int(exec_timeout) + 60)
    results_path = os.path.join(out_root, "results.jsonl")
    os.makedirs(out_root, exist_ok=True)

    done_ids: set[str] = set()
    existing: list[dict] = []
    if os.path.exists(results_path):
        with open(results_path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    done_ids.add(str(r["id"]))
                    existing.append(r)
                except Exception:
                    pass

    pending = [it for it in items if str(it["id"]) not in done_ids]
    if not pending:
        return existing

    total = len(existing) + len(pending)
    completed = len(existing)
    correct_count = sum(1 for r in existing if r.get("hard", 0))
    if existing:
        print(f"    [onec_query_rule rollout] resume {completed}/{total}", flush=True)

    results = list(existing)
    started_at: dict[str, float] = {}

    def _timeout_result(item: dict) -> dict:
        return {
            "id": str(item["id"]),
            "task_description": item.get("input", ""),
            "task_type": "1c-query",
            "hard": 0,
            "soft": 0.0,
            "fail_reason": f"task-timeout-{task_timeout}s",
            "agent_ok": False,
            "n_turns": 0,
        }

    def _run_one(item: dict) -> dict:
        started_at[str(item["id"])] = time.time()
        return process_one(
            item,
            out_root,
            skill_content,
            exec_timeout=exec_timeout,
            validate_timeout=validate_timeout,
        )

    with open(results_path, "a", encoding="utf-8") as outf:
        ex = ThreadPoolExecutor(max_workers=max(1, workers))
        try:
            futs = {ex.submit(_run_one, it): it for it in pending}
            pending_futs = set(futs)
            while pending_futs:
                done, _ = wait(pending_futs, timeout=5, return_when=FIRST_COMPLETED)
                now = time.time()
                timed_out = [
                    fut
                    for fut in pending_futs - done
                    if str(futs[fut]["id"]) in started_at
                    and now - started_at[str(futs[fut]["id"])] >= task_timeout
                ]
                for fut in done:
                    pending_futs.remove(fut)
                    res = fut.result()
                    results.append(res)
                    completed += 1
                    if res.get("hard", 0):
                        correct_count += 1
                    acc = correct_count / completed if completed else 0.0
                    print(
                        f"    [onec_query_rule] {completed}/{total} acc={acc:.3f} "
                        f"id={res['id']} hard={res.get('hard', '?')}",
                        flush=True,
                    )
                    outf.write(json.dumps(res, ensure_ascii=False) + "\n")
                    outf.flush()
                for fut in timed_out:
                    pending_futs.remove(fut)
                    fut.cancel()
                    res = _timeout_result(futs[fut])
                    results.append(res)
                    completed += 1
                    print(
                        f"    [onec_query_rule] {completed}/{total} id={res['id']} TIMEOUT",
                        flush=True,
                    )
                    outf.write(json.dumps(res, ensure_ascii=False) + "\n")
                    outf.flush()
        finally:
            ex.shutdown(wait=False, cancel_futures=True)

    return results
