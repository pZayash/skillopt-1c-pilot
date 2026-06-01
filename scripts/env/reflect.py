"""Reflect onec_query_rule: excerpt skill + XML patch parse."""

from __future__ import annotations

import json
import os
import random
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

try:
    from skillopt.model.cursor_chat import ParseError, extract_patch, patch_xml_to_skillopt
except ImportError:
    from skillopt.adapters.cursor_chat import ParseError, extract_patch, patch_xml_to_skillopt
from skillopt.envs.onec_query_rule.skill_excerpt import excerpt_skill, log_excerpt_stats
from skillopt.gradient.reflect import (
    fmt_minibatch_trajectories,
    get_payload_items,
    is_full_rewrite_minibatch_mode,
    normalize_update_mode,
    payload_label,
    truncate_payload,
)
from skillopt.model import chat_optimizer

REPO = Path(__file__).resolve().parents[3]
CASES_DIR = REPO / "skillopt" / "datasets" / "1c-query-rule" / "cases"


def _load_failure_mode(case_id: str) -> str | None:
    path = CASES_DIR / f"{case_id}.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    fm = (data.get("failure_mode") or "").strip()
    return fm if fm and fm.upper() != "TODO" else None


def _dominant_failure_mode(items: list[dict]) -> str | None:
    modes = []
    for item in items:
        fm = _load_failure_mode(str(item.get("id", "")))
        if fm:
            modes.append(fm)
    if not modes:
        return None
    return Counter(modes).most_common(1)[0][0]


def _skill_for_reflect(skill_content: str, items: list[dict]) -> str:
    fm = _dominant_failure_mode(items)
    excerpt = excerpt_skill(skill_content, fm, max_tokens=4000)
    log_excerpt_stats(skill_content, excerpt)
    return excerpt


def _parse_reflect_response(response: str, batch_size: int, update_mode: str) -> dict | None:
    try:
        parsed = extract_patch(response)
        if not parsed:
            return None
        result = patch_xml_to_skillopt(parsed, batch_size=batch_size)
        if not is_full_rewrite_minibatch_mode(update_mode):
            if "patch" not in result:
                return None
        return result
    except ParseError:
        return None


def run_error_analyst_minibatch(
    skill_content: str,
    items: list[dict],
    prediction_dir: str,
    edit_budget: int = 4,
    *,
    system_prompt: str | None = None,
    rejection_context: str = "",
    trajectory_memory_context: str = "",
    step_buffer_context: str = "",
    meta_skill_context: str = "",
    update_mode: str = "patch",
) -> dict | None:
    mode = normalize_update_mode(update_mode)
    actual_system = system_prompt or ""
    if not actual_system.strip():
        from skillopt.envs.base import load_prompt

        actual_system = load_prompt("analyst_error")

    trajectories_text = fmt_minibatch_trajectories(items, prediction_dir)
    if not trajectories_text.strip():
        return None

    skill_part = _skill_for_reflect(skill_content, items)
    user = f"## Current Skill\n{skill_part}\n\n"
    if is_full_rewrite_minibatch_mode(mode):
        user += (
            "## Update Format\n"
            "Produce one complete replacement skill candidate for this minibatch. "
            "Do not output edits, patches, or revise suggestions.\n\n"
        )
    else:
        user += f"## {payload_label(mode, title=True)} Budget\nProduce at most L={edit_budget} {payload_label(mode)}.\n\n"

    ctx = step_buffer_context or rejection_context or ""
    if trajectory_memory_context:
        ctx = f"{ctx}\n{trajectory_memory_context}" if ctx else trajectory_memory_context
    if ctx.strip():
        user += f"## Previous Steps in This Epoch\n{ctx}\n\n"
    if meta_skill_context.strip():
        user += meta_skill_context + "\n\n"
    user += f"## Failed Trajectories ({len(items)} total)\n{trajectories_text}"

    try:
        response, _ = chat_optimizer(
            system=actual_system,
            user=user,
            max_completion_tokens=4096,
            retries=3,
            stage="analyst",
        )
        result = _parse_reflect_response(response, len(items), mode)
        if result and "patch" in result:
            result["source_type"] = "failure"
            if not is_full_rewrite_minibatch_mode(mode):
                truncate_payload(result["patch"], edit_budget, mode)
            return result
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    return None


def run_success_analyst_minibatch(
    skill_content: str,
    items: list[dict],
    prediction_dir: str,
    edit_budget: int = 4,
    *,
    system_prompt: str | None = None,
    trajectory_memory_context: str = "",
    step_buffer_context: str = "",
    meta_skill_context: str = "",
    update_mode: str = "patch",
) -> dict | None:
    mode = normalize_update_mode(update_mode)
    from skillopt.envs.base import load_prompt

    actual_system = system_prompt or load_prompt("analyst_success")

    trajectories_text = fmt_minibatch_trajectories(items, prediction_dir)
    if not trajectories_text.strip():
        return None

    skill_part = _skill_for_reflect(skill_content, items)
    user = f"## Current Skill\n{skill_part}\n\n"
    if is_full_rewrite_minibatch_mode(mode):
        user += (
            "## Update Format\n"
            "Produce one complete replacement skill candidate for this minibatch. "
            "Do not output edits, patches, or revise suggestions.\n\n"
        )
    else:
        user += f"## {payload_label(mode, title=True)} Budget\nProduce at most L={edit_budget} {payload_label(mode)}.\n\n"

    ctx = step_buffer_context or trajectory_memory_context or ""
    if ctx.strip():
        user += f"## Previous Steps in This Epoch\n{ctx}\n\n"
    if meta_skill_context.strip():
        user += meta_skill_context + "\n\n"
    user += f"## Successful Trajectories ({len(items)} total)\n{trajectories_text}"

    try:
        response, _ = chat_optimizer(
            system=actual_system,
            user=user,
            max_completion_tokens=4096,
            retries=3,
            stage="analyst",
        )
        result = _parse_reflect_response(response, len(items), mode)
        if result and "patch" in result:
            result["source_type"] = "success"
            if not is_full_rewrite_minibatch_mode(mode):
                truncate_payload(result["patch"], edit_budget, mode)
            return result
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    return None


def _split_minibatches(items: list, batch_size: int) -> list[list]:
    return [items[i : i + batch_size] for i in range(0, len(items), batch_size)]


def _shuffle_for_minibatch(items: list, seed: int | None) -> list:
    ordered = list(items)
    if seed is None:
        return ordered
    random.Random(seed).shuffle(ordered)
    return ordered


def run_minibatch_reflect(
    results: list[dict],
    skill_content: str,
    prediction_dir: str,
    patches_dir: str,
    workers: int,
    failure_only: bool,
    minibatch_size: int = 8,
    edit_budget: int = 4,
    random_seed: int | None = None,
    *,
    error_system: str | None = None,
    success_system: str | None = None,
    rejection_context: str = "",
    trajectory_memory_context: str = "",
    step_buffer_context: str = "",
    meta_skill_context: str = "",
    update_mode: str = "patch",
) -> list[dict | None]:
    os.makedirs(patches_dir, exist_ok=True)

    failures = [r for r in results if not r.get("hard") or float(r.get("hard", 0)) < 1e-9]
    successes = [r for r in results if r.get("hard")] if not failure_only else []

    failures = _shuffle_for_minibatch(failures, random_seed)
    successes = _shuffle_for_minibatch(successes, None if random_seed is None else random_seed + 1)

    fail_batches = _split_minibatches(failures, minibatch_size)
    succ_batches = _split_minibatches(successes, minibatch_size)

    print(
        f"    [2/6 REFLECT minibatch] "
        f"failure={len(failures)}→{len(fail_batches)} groups  "
        f"success={len(successes)}→{len(succ_batches)} groups  "
        f"(M={minibatch_size}, L={edit_budget}, workers={workers})"
    )

    raw_patches: list[dict | None] = []
    pending_fail: list[tuple[int, list[dict]]] = []
    for idx, batch in enumerate(fail_batches):
        path = os.path.join(patches_dir, f"minibatch_fail_{idx:03d}.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                raw_patches.append(json.load(f))
        else:
            pending_fail.append((idx, batch))

    pending_succ: list[tuple[int, list[dict]]] = []
    for idx, batch in enumerate(succ_batches):
        path = os.path.join(patches_dir, f"minibatch_succ_{idx:03d}.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                raw_patches.append(json.load(f))
        else:
            pending_succ.append((idx, batch))

    def _do_fail(idx: int, batch: list[dict]) -> tuple[str, dict | None]:
        patch = run_error_analyst_minibatch(
            skill_content,
            batch,
            prediction_dir,
            edit_budget=edit_budget,
            system_prompt=error_system,
            step_buffer_context=step_buffer_context,
            rejection_context=rejection_context,
            trajectory_memory_context=trajectory_memory_context,
            meta_skill_context=meta_skill_context,
            update_mode=update_mode,
        )
        return f"minibatch_fail_{idx:03d}", patch

    def _do_succ(idx: int, batch: list[dict]) -> tuple[str, dict | None]:
        patch = run_success_analyst_minibatch(
            skill_content,
            batch,
            prediction_dir,
            edit_budget=edit_budget,
            system_prompt=success_system,
            step_buffer_context=step_buffer_context,
            trajectory_memory_context=trajectory_memory_context,
            meta_skill_context=meta_skill_context,
            update_mode=update_mode,
        )
        return f"minibatch_succ_{idx:03d}", patch

    all_pending = (
        [("fail", idx, batch) for idx, batch in pending_fail]
        + [("succ", idx, batch) for idx, batch in pending_succ]
    )

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {}
        for kind, idx, batch in all_pending:
            if kind == "fail":
                futs[ex.submit(_do_fail, idx, batch)] = (kind, idx, len(batch))
            else:
                futs[ex.submit(_do_succ, idx, batch)] = (kind, idx, len(batch))

        for i, fut in enumerate(as_completed(futs), 1):
            kind, idx, batch_len = futs[fut]
            tag, patch = fut.result()
            if patch:
                path = os.path.join(patches_dir, f"{tag}.json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(patch, f, ensure_ascii=False, indent=2)
                raw_patches.append(patch)
            n_edits = len(get_payload_items(patch.get("patch", {}) if patch else {}, update_mode))
            print(
                f"      [analyst] {i}/{len(all_pending)} {tag} "
                f"({batch_len} trajs) → {n_edits} {payload_label(update_mode)}"
            )

    return raw_patches
