#!/usr/bin/env python3
"""Синхронизация движка SkillOpt (microsoft/SkillOpt) в tools/skillopt/.

Источник: tools/skillopt/ (git clone upstream — в .gitignore проекта).
Артефакты проекта (datasets/adapters/configs) — в skillopt/ под git.

Идея простая: git pull --ff-only + записать commit SHA в last-sync.json,
проверить наличие критичных файлов (entry-points, env _template).

См. docs/ai/skillopt-датасеты.md
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = ROOT / "tools" / "skillopt"
MANIFEST = Path(__file__).resolve().parent / "last-sync.json"
ONEC_ENV_SRC = ROOT / "skillopt" / "envs" / "onec_query_rule"
ONEC_ENV_DST = UPSTREAM / "skillopt" / "envs" / "onec_query_rule"
CURSOR_CHAT_SRC = ROOT / "skillopt" / "adapters" / "cursor_chat.py"
CURSOR_CHAT_DST = UPSTREAM / "skillopt" / "model" / "cursor_chat.py"
KPSR_CURSOR_CHAT_MARKER = "# KPSR: cursor_chat backend"
KPSR_REGISTRY_MARKER = "# KPSR: onec_query_rule env"
KPSR_REGISTRY_BLOCK = f"""    {KPSR_REGISTRY_MARKER} (tools/skillopt-sync/sync.py)
    try:
        from skillopt.envs.onec_query_rule.adapter import OneCQueryRuleAdapter
        _ENV_REGISTRY["onec_query_rule"] = OneCQueryRuleAdapter
    except ImportError:
        pass
"""
UPSTREAM_URL = "https://github.com/microsoft/SkillOpt"

# Файлы, без которых SkillOpt считается сломанным
SENTINEL_PATHS = (
    "pyproject.toml",
    "skillopt/__init__.py",
    "skillopt/envs/base.py",
    "skillopt/envs/_template/env_template.py",
    "skillopt/envs/_template/config_template.yaml",
    "configs/_base_/default.yaml",
)


def run(cmd: list[str], cwd: Path | None = None) -> str:
    print("+", " ".join(cmd))
    return subprocess.check_output(cmd, cwd=cwd, text=True)


def ensure_clone() -> None:
    if UPSTREAM.is_dir() and (UPSTREAM / ".git").exists():
        return
    print(f"Нет {UPSTREAM}. Клонирую upstream (--depth 1).")
    UPSTREAM.parent.mkdir(parents=True, exist_ok=True)
    run(["git", "clone", "--depth", "1", UPSTREAM_URL, str(UPSTREAM)])


def upstream_commit() -> str:
    return run(["git", "-C", str(UPSTREAM), "rev-parse", "HEAD"]).strip()


def pull_upstream(skip_pull: bool) -> None:
    if skip_pull:
        return
    # shallow clone не умеет ff-only — делаем fetch + reset
    run(["git", "-C", str(UPSTREAM), "fetch", "--depth", "1", "origin", "HEAD"])
    run(["git", "-C", str(UPSTREAM), "reset", "--hard", "FETCH_HEAD"])


def verify_sentinels() -> list[str]:
    missing: list[str] = []
    for rel in SENTINEL_PATHS:
        if not (UPSTREAM / rel).exists():
            missing.append(rel)
    return missing


def copy_onec_query_rule_env() -> None:
    """Скопировать env из git-репо в upstream clone (tools/skillopt gitignored)."""
    if not ONEC_ENV_SRC.is_dir():
        raise FileNotFoundError(f"Нет исходников env: {ONEC_ENV_SRC}")
    if ONEC_ENV_DST.exists():
        shutil.rmtree(ONEC_ENV_DST)
    shutil.copytree(ONEC_ENV_SRC, ONEC_ENV_DST)
    print(f"  env: {ONEC_ENV_SRC.relative_to(ROOT)} -> {ONEC_ENV_DST.relative_to(ROOT)}")


def _patch_train_registry(train_py: Path) -> bool:
    text = train_py.read_text(encoding="utf-8")
    block = KPSR_REGISTRY_BLOCK
    if KPSR_REGISTRY_MARKER in text:
        pattern = re.compile(
            rf"    {re.escape(KPSR_REGISTRY_MARKER)}.*?except ImportError:\n        pass\n",
            re.DOTALL,
        )
        new_text, n = pattern.subn(block, text)
        if n:
            train_py.write_text(new_text, encoding="utf-8")
            return True
        return False
    needle = '        _ENV_REGISTRY["swebench"] = SWEBenchAdapter\n    except ImportError:\n        pass\n'
    if needle not in text:
        needle = "def get_adapter(cfg: dict):"
        if needle not in text:
            raise ValueError(f"Не найден anchor для registry patch в {train_py}")
        new_text = text.replace(needle, block + "\n\n" + needle, 1)
    else:
        new_text = text.replace(needle, needle + "\n" + block, 1)
    train_py.write_text(new_text, encoding="utf-8")
    return True


def copy_cursor_chat_module() -> None:
    if not CURSOR_CHAT_SRC.is_file():
        raise FileNotFoundError(f"Нет {CURSOR_CHAT_SRC}")
    CURSOR_CHAT_DST.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(CURSOR_CHAT_SRC, CURSOR_CHAT_DST)
    print(f"  model: {CURSOR_CHAT_SRC.relative_to(ROOT)} -> {CURSOR_CHAT_DST.relative_to(ROOT)}")


def _replace_once(path: Path, old: str, new: str, *, label: str) -> bool:
    text = path.read_text(encoding="utf-8")
    if old not in text:
        if new.split("\n", 1)[0].strip() in text:
            return False
        raise ValueError(f"{label}: anchor not found in {path}")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    print(f"  patch: {label} -> {path.relative_to(ROOT)}")
    return True


def patch_upstream_cursor_chat() -> None:
    """Регистрация cursor_chat backend в upstream SkillOpt."""
    copy_cursor_chat_module()

    backend_cfg = UPSTREAM / "skillopt/model/backend_config.py"
    _replace_once(
        backend_cfg,
        '    if OPTIMIZER_BACKEND not in {"openai_chat", "claude_chat"}:',
        '    if OPTIMIZER_BACKEND not in {"openai_chat", "claude_chat", "cursor_chat"}:',
        label="backend_config allowed optimizers",
    )
    _replace_once(
        backend_cfg,
        '    return OPTIMIZER_BACKEND in {"openai_chat", "claude_chat"}',
        '    return OPTIMIZER_BACKEND in {"openai_chat", "claude_chat", "cursor_chat"}',
        label="backend_config is_optimizer_chat",
    )

    common = UPSTREAM / "skillopt/model/common.py"
    _replace_once(
        common,
        '    "qwen_chat": "Qwen/Qwen3.5-4B",',
        '    "qwen_chat": "Qwen/Qwen3.5-4B",\n    "cursor_chat": "gpt-5.5",',
        label="common default model cursor_chat",
    )
    _replace_once(
        common,
        '    "qwen_chat": "qwen_chat",',
        '    "qwen_chat": "qwen_chat",\n    "cursor_chat": "cursor_chat",',
        label="common alias cursor_chat",
    )

    init_py = UPSTREAM / "skillopt/model/__init__.py"
    if KPSR_CURSOR_CHAT_MARKER not in init_py.read_text(encoding="utf-8"):
        _replace_once(
            init_py,
            "    if get_optimizer_backend() == \"claude_chat\":",
            f"    {KPSR_CURSOR_CHAT_MARKER}\n"
            "    if get_optimizer_backend() == \"cursor_chat\":\n"
            "        from skillopt.model import cursor_chat as _cursor_chat\n"
            "        return _cursor_chat.chat_optimizer(\n"
            "            system=system, user=user,\n"
            "            max_completion_tokens=max_completion_tokens,\n"
            "            retries=retries, stage=stage,\n"
            "            reasoning_effort=reasoning_effort, timeout=timeout,\n"
            "        )\n"
            "    if get_optimizer_backend() == \"claude_chat\":",
            label="__init__ chat_optimizer cursor_chat",
        )
        _replace_once(
            init_py,
            "    if get_optimizer_backend() == \"claude_chat\":\n"
            "        return _claude.chat_optimizer_messages(",
            "    if get_optimizer_backend() == \"cursor_chat\":\n"
            "        from skillopt.model import cursor_chat as _cursor_chat\n"
            "        return _cursor_chat.chat_optimizer_messages(\n"
            "            messages=messages,\n"
            "            max_completion_tokens=max_completion_tokens,\n"
            "            retries=retries, stage=stage,\n"
            "            reasoning_effort=reasoning_effort,\n"
            "            tools=tools, tool_choice=tool_choice,\n"
            "            return_message=return_message, timeout=timeout,\n"
            "        )\n"
            "    if get_optimizer_backend() == \"claude_chat\":\n"
            "        return _claude.chat_optimizer_messages(",
            label="__init__ chat_optimizer_messages cursor_chat",
        )
        _replace_once(
            init_py,
            "    if normalized in {\"qwen\", \"qwen_chat\"}:",
            "    if normalized in {\"cursor_chat\"}:\n"
            "        set_optimizer_backend(\"cursor_chat\")\n"
            "        set_target_backend(\"openai_chat\")\n"
            "        return \"cursor_chat\"\n"
            "    if normalized in {\"qwen\", \"qwen_chat\"}:",
            label="__init__ set_backend cursor_chat",
        )
        text = init_py.read_text(encoding="utf-8")
        if "_cursor_chat.get_token_summary()" not in text:
            _replace_once(
                init_py,
                "    qwen_summary = _qwen.get_token_summary()",
                "    try:\n"
                "        from skillopt.model import cursor_chat as _cursor_chat\n"
                "        cursor_summary = _cursor_chat.get_token_summary()\n"
                "    except ImportError:\n"
                "        cursor_summary = {}\n"
                "    qwen_summary = _qwen.get_token_summary()",
                label="__init__ get_token_summary import",
            )
            _replace_once(
                init_py,
                "    summary[\"_total\"] = total\n    return summary",
                "    for stage, values in cursor_summary.items():\n"
                "        if stage == \"_total\":\n"
                "            continue\n"
                "        if stage not in summary:\n"
                "            summary[stage] = values\n"
                "            continue\n"
                "        summary[stage][\"calls\"] += values[\"calls\"]\n"
                "        summary[stage][\"prompt_tokens\"] += values[\"prompt_tokens\"]\n"
                "        summary[stage][\"completion_tokens\"] += values[\"completion_tokens\"]\n"
                "        summary[stage][\"total_tokens\"] += values[\"total_tokens\"]\n"
                "    summary[\"_total\"] = total\n    return summary",
                label="__init__ get_token_summary merge",
            )
        _replace_once(
            init_py,
            "    _qwen.reset_token_tracker()",
            "    _qwen.reset_token_tracker()\n"
            "    try:\n"
            "        from skillopt.model import cursor_chat as _cursor_chat\n"
            "        _cursor_chat.reset_token_tracker()\n"
            "    except ImportError:\n"
            "        pass",
            label="__init__ reset_token_tracker",
        )

    trainer = UPSTREAM / "skillopt/engine/trainer.py"
    _replace_once(
        trainer,
        "            elif backend in {\"qwen\", \"qwen_chat\"}:",
        "            elif backend in {\"cursor_chat\"}:\n"
        "                optimizer_backend = optimizer_backend or \"cursor_chat\"\n"
        "                target_backend = target_backend or \"openai_chat\"\n"
        "            elif backend in {\"qwen\", \"qwen_chat\"}:",
        label="trainer backend cursor_chat",
    )
    if "configure_cursor_chat" not in trainer.read_text(encoding="utf-8"):
        _replace_once(
            trainer,
            "        configure_qwen_chat(",
            "        try:\n"
            "            from skillopt.model import cursor_chat as _cursor_chat\n"
            "            _cursor_chat.configure_cursor_chat(\n"
            "                timeout_s=float(cfg.get(\"cursor_chat_timeout_s\") or 120),\n"
            "            )\n"
            "        except ImportError:\n"
            "            pass\n"
            "        configure_qwen_chat(",
            label="trainer configure_cursor_chat",
        )


def patch_upstream_train_registry() -> None:
    for rel in ("scripts/train.py", "scripts/eval_only.py"):
        path = UPSTREAM / rel
        if path.is_file():
            _patch_train_registry(path)
            print(f"  registry: patched {rel}")


def write_manifest(commit: str) -> None:
    manifest = {
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "upstream_repo": UPSTREAM_URL,
        "upstream_commit": commit,
        "upstream_path": str(UPSTREAM.relative_to(ROOT)).replace("\\", "/"),
        "sentinels_ok": SENTINEL_PATHS,
    }
    MANIFEST.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def sync(dry_run: bool, skip_pull: bool) -> int:
    ensure_clone()
    before = upstream_commit()

    if dry_run:
        print(f"Upstream commit (current): {before}")
        print("Dry-run: pull/manifest пропущены.")
        return 0

    pull_upstream(skip_pull)
    after = upstream_commit()

    missing = verify_sentinels()
    if missing:
        print("ERROR: отсутствуют ожидаемые файлы upstream:", file=sys.stderr)
        for p in missing:
            print(f"  - {p}", file=sys.stderr)
        return 2

    copy_onec_query_rule_env()
    patch_upstream_train_registry()
    patch_upstream_cursor_chat()

    write_manifest(after)
    print(f"\nUpstream: {before[:12]} -> {after[:12]}")
    print(f"Манифест: {MANIFEST.relative_to(ROOT)}")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dry-run", action="store_true", help="Только показать текущий SHA")
    p.add_argument("--skip-pull", action="store_true", help="Не делать fetch+reset")
    args = p.parse_args()
    return sync(dry_run=args.dry_run, skip_pull=args.skip_pull)


if __name__ == "__main__":
    raise SystemExit(main())
