#!/usr/bin/env python3
"""
Собрать 20 reflect-промптов для smoke_optimizer из артефактов пилота.

Источник: outputs/skillopt_onec_query_rule_* (train rollout + val baseline).
Не выдумывает кейсы — только реальные trajectories и шаблон reflect.
"""

from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_PILOT = REPO / "outputs/skillopt_onec_query_rule_gpt-5.5_20260531_124728"
ANALYST_ERROR = REPO / "skillopt/envs/onec_query_rule/prompts/analyst_error.md"
ANALYST_SUCCESS = REPO / "skillopt/envs/onec_query_rule/prompts/analyst_success.md"
CASES_DIR = REPO / "skillopt/datasets/1c-query-rule/cases"
EDIT_BUDGET = 2


def _load_case(case_id: str) -> dict:
    path = CASES_DIR / f"{case_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _fail_reason_from_conversation(conv: list) -> str:
    for msg in reversed(conv):
        if msg.get("role") == "system" and "Failure:" in msg.get("content", ""):
            m = re.search(r"Failure:\s*(.+)", msg["content"], re.DOTALL)
            if m:
                return m.group(1).strip().split("\n")[0][:500]
        content = msg.get("content") or ""
        if isinstance(content, str) and "Failure:" in content:
            m = re.search(r"Failure:\s*(.+)", content, re.DOTALL)
            if m:
                return m.group(1).strip().split("\n")[0][:500]
    return ""


def _fmt_trajectory(conversation: list, max_chars: int = 12000) -> str:
    parts: list[str] = []
    for msg in conversation:
        role = msg.get("role") or msg.get("type") or "unknown"
        content = msg.get("content") or ""
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        parts.append(f"[{role}]\n{content.strip()}")
    text = "\n\n".join(parts)
    if len(text) > max_chars:
        head = text[: max_chars // 2]
        tail = text[-max_chars // 2 :]
        text = head + "\n...[truncated]...\n" + tail
    return text


def _fmt_minibatch(items: list[dict], prediction_dir: Path) -> str:
    parts: list[str] = []
    for idx, item in enumerate(items, 1):
        tid = item["id"]
        conv_path = prediction_dir / tid / "conversation.json"
        if not conv_path.is_file():
            continue
        conversation = json.loads(conv_path.read_text(encoding="utf-8"))
        header = (
            f"### Trajectory {idx} (id={tid})\n"
            f"Task: {item.get('task_description', '')}\n"
            f"Failure reason: {item.get('fail_reason', '')}\n"
        )
        parts.append(header + "\n" + _fmt_trajectory(conversation))
    return "\n\n---\n\n".join(parts)


def _build_item(case_id: str, prediction_dir: Path, hard: float) -> dict | None:
    conv_path = prediction_dir / case_id / "conversation.json"
    if not conv_path.is_file():
        return None
    conv = json.loads(conv_path.read_text(encoding="utf-8"))
    case = _load_case(case_id)
    return {
        "id": case_id,
        "task_description": case.get("input", ""),
        "hard": hard,
        "fail_reason": _fail_reason_from_conversation(conv) if hard < 1 else "",
        "n_turns": len(conv),
    }


def _failure_user(skill: str, items: list[dict], prediction_dir: Path) -> str:
    trajectories = _fmt_minibatch(items, prediction_dir)
    return (
        f"## Current Skill\n{skill}\n\n"
        f"## Patch Budget\n"
        f"Produce at most L={EDIT_BUDGET} edits.\n\n"
        f"## Failed Trajectories ({len(items)} total)\n{trajectories}"
    )


def _success_user(skill: str, items: list[dict], prediction_dir: Path) -> str:
    trajectories = _fmt_minibatch(items, prediction_dir)
    return (
        f"## Current Skill\n{skill}\n\n"
        f"## Patch Budget\n"
        f"Produce at most L={EDIT_BUDGET} edits.\n\n"
        f"## Successful Trajectories ({len(items)} total)\n{trajectories}"
    )


def _write_prompt(path: Path, system: str, user: str) -> None:
    path.write_text(
        f"---SYSTEM---\n{system.strip()}\n---USER---\n{user.strip()}\n",
        encoding="utf-8",
    )


def _load_predictions(pilot_dir: Path) -> tuple[Path, Path, list[str], list[str]]:
    train_pred = pilot_dir / "steps/step_0001/rollout/predictions"
    val_pred = pilot_dir / "selection_eval_baseline/predictions"
    train_ids = sorted(p.stem for p in train_pred.iterdir() if p.is_dir())
    val_ids = sorted(p.stem for p in val_pred.iterdir() if p.is_dir())
    return train_pred, val_pred, train_ids, val_ids


def build_prompts(pilot_dir: Path, out_dir: Path, count: int = 20) -> list[dict]:
    skill_path = pilot_dir / "skills/skill_v0000.md"
    if not skill_path.is_file():
        skill_path = REPO / ".cursor/skills/1c-query-rule/SKILL.md"
    skill = skill_path.read_text(encoding="utf-8")
    system_fail = ANALYST_ERROR.read_text(encoding="utf-8")
    system_succ = ANALYST_SUCCESS.read_text(encoding="utf-8")

    train_pred, val_pred, train_ids, val_ids = _load_predictions(pilot_dir)

    # hard из отчёта пилота
    train_hard = {"query-rule-0004": 1.0}
    failures: list[tuple[str, Path, dict]] = []
    successes: list[tuple[str, Path, dict]] = []

    for tid in train_ids:
        hard = train_hard.get(tid, 0.0)
        item = _build_item(tid, train_pred, hard)
        if item:
            (successes if hard >= 1 else failures).append(("train", train_pred, item))

    for tid in val_ids:
        item = _build_item(tid, val_pred, 0.0)
        if item:
            failures.append(("val", val_pred, item))

    out_dir.mkdir(parents=True, exist_ok=True)
    meta: list[dict] = []
    idx = 0

    def emit(system: str, user: str, kind: str, batch_ids: list[str]) -> None:
        nonlocal idx
        if idx >= count:
            return
        idx += 1
        fname = f"{idx:02d}.txt"
        _write_prompt(out_dir / fname, system, user)
        meta.append({"file": fname, "kind": kind, "ids": batch_ids})

    # Фиксированные батчи из пилота (seed 1043 на 4 fail train)
    train_fail_items = [it for src, _, it in failures if src == "train"]
    random.Random(1043).shuffle(train_fail_items)
    for batch in [train_fail_items[i : i + 3] for i in range(0, len(train_fail_items), 3)]:
        if len(batch) >= 2 and idx < count:
            ids = [b["id"] for b in batch]
            user = _failure_user(skill, batch, train_pred)
            emit(system_fail, user, "failure_train", ids)

    # Val failure minibatch (3 кейса)
    val_items = [it for src, pred, it in failures if src == "val"]
    if len(val_items) >= 2 and idx < count:
        batch = val_items[:3]
        emit(
            system_fail,
            _failure_user(skill, batch, val_pred),
            "failure_val",
            [b["id"] for b in batch],
        )

    # Success (единственный train pass)
    succ_items = [it for _, _, it in successes]
    if succ_items and idx < count:
        emit(
            system_succ,
            _success_user(skill, succ_items[:1], train_pred),
            "success_train",
            [succ_items[0]["id"]],
        )

    # Дополнительные failure-комбинации (разные seed), только train fail pool
    train_pool = [it for src, _, it in failures if src == "train"]
    seed = 2000
    seen_batches: set[tuple[str, ...]] = set()
    max_seed = seed + 50
    while idx < count and len(train_pool) >= 2 and seed < max_seed:
        shuffled = list(train_pool)
        random.Random(seed).shuffle(shuffled)
        seed += 1
        for size in (3, 2):
            if idx >= count:
                break
            batch = shuffled[:size]
            key = tuple(sorted(b["id"] for b in batch))
            if key in seen_batches:
                continue
            seen_batches.add(key)
            emit(
                system_fail,
                _failure_user(skill, batch, train_pred),
                "failure_train_seed",
                list(key),
            )

    # Val singles
    for _, pred, item in [x for x in failures if x[0] == "val"]:
        if idx >= count:
            break
        key = (item["id"],)
        if key in seen_batches:
            continue
        seen_batches.add(key)
        emit(
            system_fail,
            _failure_user(skill, [item], pred),
            "failure_val_single",
            [item["id"]],
        )

    # Train singles
    for _, pred, item in [x for x in failures if x[0] == "train" and x[2].get("hard", 0) < 1]:
        if idx >= count:
            break
        key = (item["id"],)
        if key in seen_batches:
            continue
        seen_batches.add(key)
        emit(
            system_fail,
            _failure_user(skill, [item], pred),
            "failure_train_single",
            [item["id"]],
        )

    # Success repeat с другим budget-контекстом (тот же trajectory — реальная работа)
    if succ_items and idx < count:
        emit(
            system_succ,
            _success_user(skill, succ_items[:1], train_pred),
            "success_train_repeat",
            [succ_items[0]["id"]],
        )

    manifest = out_dir / "manifest.json"
    manifest.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--pilot-dir", type=Path, default=DEFAULT_PILOT)
    p.add_argument(
        "--out-dir",
        type=Path,
        default=REPO / "skillopt/scripts/smoke_optimizer_prompts",
    )
    p.add_argument("--count", type=int, default=20)
    args = p.parse_args()
    meta = build_prompts(args.pilot_dir, args.out_dir, args.count)
    print(json.dumps({"written": len(meta), "out_dir": str(args.out_dir)}, ensure_ascii=False))
    return 0 if len(meta) >= 20 else 1


if __name__ == "__main__":
    raise SystemExit(main())
