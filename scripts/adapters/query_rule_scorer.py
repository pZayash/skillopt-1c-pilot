"""
Scorer для скилла 1c-query-rule.

evaluate(prediction, ground_truth) → float 0..1
- prediction: текст запроса 1С (ответ target-LLM)
- ground_truth: эталонный запрос из кейса (используется как референс,
  в фазе 1 не сравнивается через query_post)

Фаза 1 (сейчас): валидация синтаксиса через MCP tool `validate_query_post`
  pass = 1.0, fail = 0.0; fail_reason = текст ошибки.

Фаза 2 (TODO): прогнать prediction и ground_truth через `query_post`,
  сравнить result-set'ы → семантическая эквивалентность.

MCP endpoint и Bearer читаются из .cursor/mcp.json (entry `dev_dt`).
Без внешних зависимостей — urllib + json.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
MCP_CONFIG = ROOT / ".cursor" / "mcp.json"
MCP_SERVER_NAME = "dev_dt"
MCP_RPC_SUFFIX = "/rpc"

QUERY_LIKE = re.compile(
    r"\b(ВЫБРАТЬ|SELECT|УНИЧТОЖИТЬ|DROP|УДАЛИТЬ|DELETE|УПОРЯДОЧИТЬ|ИЗ|FROM)\b",
    re.IGNORECASE,
)


@dataclass
class ScoreResult:
    score: float = 0.0
    fail_reason: str | None = None
    raw: dict = field(default_factory=dict)


# ---------- MCP HTTP ----------

class MCPError(Exception):
    pass


def _url_for_sandbox_if_needed(url: str) -> str:
    """В Docker 127.0.0.1 — это контейнер; MCP на хосте — host.docker.internal (как mcp-call.sh)."""
    import os

    override = os.environ.get("SKILLOPT_MCP_URL", "").strip()
    if override:
        base = override.rstrip("/")
        return base if base.endswith(MCP_RPC_SUFFIX) else base + MCP_RPC_SUFFIX

    if Path("/.dockerenv").is_file():
        if "127.0.0.1" in url:
            url = url.replace("127.0.0.1", "host.docker.internal")
        if "localhost" in url:
            url = url.replace("localhost", "host.docker.internal")
    return url


def _load_mcp_endpoint(server: str = MCP_SERVER_NAME) -> tuple[str, dict]:
    data = json.loads(MCP_CONFIG.read_text(encoding="utf-8"))
    cfg = data.get("mcpServers", {}).get(server)
    if not cfg or "url" not in cfg:
        raise MCPError(f"{MCP_CONFIG} не содержит mcpServers.{server}.url")
    url = _url_for_sandbox_if_needed(cfg["url"].rstrip("/") + MCP_RPC_SUFFIX)
    headers = dict(cfg.get("headers", {}))
    headers.setdefault("Content-Type", "application/json")
    return url, headers


def call_tool(name: str, arguments: dict, timeout_s: float = 30.0,
              server: str = MCP_SERVER_NAME) -> dict:
    """JSON-RPC 2.0 tools/call. Возвращает result или бросает MCPError."""
    url, headers = _load_mcp_endpoint(server)
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    req = urllib.request.Request(
        url=url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        raise MCPError(f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')[:300]}")
    except urllib.error.URLError as e:
        raise MCPError(f"URLError: {e}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise MCPError(f"bad JSON: {e}; raw[:300]={raw[:300]}")
    if "error" in data:
        raise MCPError(f"RPC error: {data['error']}")
    return data.get("result", {})


def _content_text(result: dict) -> str:
    """Достать первый text из content[]."""
    for item in result.get("content", []):
        if item.get("type") == "text":
            return item.get("text", "")
    return ""


# ---------- Извлечение запроса из ответа LLM ----------

def extract_query_text(llm_response: str) -> str:
    """
    LLM может вернуть запрос в ```1c ... ``` блоке или как строку с | continuation.
    Возвращаем «лучший кандидат» — длиннейший фрагмент с ключевыми словами запроса.
    """
    candidates: list[str] = []

    # 1) fenced code blocks ```1c / ```bsl / ```sql
    for m in re.finditer(r"```(?:1c|bsl|sql)?\s*\n(.+?)```", llm_response, re.DOTALL | re.IGNORECASE):
        candidates.append(m.group(1).strip())

    # 2) BSL-строки в кавычках "ВЫБРАТЬ ... ";
    for m in re.finditer(r'"\s*(ВЫБРАТЬ|SELECT)\b[\s\S]*?"', llm_response, re.IGNORECASE):
        candidates.append(_strip_bsl_quotes(m.group(0)))

    if not candidates:
        # fallback — весь ответ, если выглядит как запрос
        if QUERY_LIKE.search(llm_response):
            return llm_response.strip()
        return llm_response.strip()

    # лучший — самый длинный с ключевыми словами
    candidates.sort(key=lambda s: (bool(QUERY_LIKE.search(s)), len(s)), reverse=True)
    return candidates[0]


def _normalize_query_continuations(text: str) -> str:
    """Убрать BSL-продолжения строк (| после отступа), как в ground_truth из дампа."""
    lines = []
    for ln in text.split("\n"):
        ln = ln.lstrip()
        if ln.startswith("|"):
            ln = ln[1:].lstrip()
        lines.append(ln)
    return "\n".join(lines).strip()


def _strip_bsl_quotes(s: str) -> str:
    s = s.strip()
    if s.startswith('"') and s.endswith('"'):
        s = s[1:-1]
    return _normalize_query_continuations(s)


# ---------- evaluate ----------

def evaluate(prediction: str, ground_truth: str | None = None,
             timeout_s: float = 30.0) -> ScoreResult:
    """
    Главный API SkillOpt-evaluator. Возвращает 0..1.
    Сейчас: 1.0 если validate_query_post pass, 0.0 если fail.
    ground_truth не используется (TODO фаза 2).
    """
    if not prediction.strip():
        return ScoreResult(score=0.0, fail_reason="empty prediction")

    query = _normalize_query_continuations(extract_query_text(prediction))
    if not QUERY_LIKE.search(query):
        return ScoreResult(
            score=0.0,
            fail_reason="no query keywords in extracted text",
            raw={"extracted_preview": query[:200]},
        )

    try:
        result = call_tool(
            "validate_query_post",
            {"query": query},
            timeout_s=timeout_s,
        )
    except MCPError as e:
        return ScoreResult(score=0.0, fail_reason=f"MCP: {e}")

    text = _content_text(result)
    is_error = result.get("isError", False)

    if is_error:
        return ScoreResult(
            score=0.0,
            fail_reason=text.strip() or "validate_query_post isError",
            raw=result,
        )

    ok, fail = _interpret_validate_text(text)
    if not ok:
        return ScoreResult(
            score=0.0,
            fail_reason=fail or text.strip() or "validate_query_post reported error",
            raw=result,
        )

    return ScoreResult(score=1.0, raw=result)


ERROR_MARKERS = (
    "ошибк", "не найден", "not found", "fail",
    "неоднозначн", "неверн",
)


def _interpret_validate_text(text: str) -> tuple[bool, str | None]:
    """Разобрать JSON validate_query_post; иначе эвристика по тексту."""
    stripped = text.strip()
    if not stripped:
        return False, "empty validate response"
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        if _looks_like_query_error(stripped):
            return False, stripped
        return True, None
    if isinstance(data, dict) and "valid" in data:
        if data.get("valid"):
            return True, None
        errs = data.get("errors") or []
        if errs:
            return False, "; ".join(str(e) for e in errs)
        return False, "valid=false"
    if _looks_like_query_error(stripped):
        return False, stripped
    return True, None


def _looks_like_query_error(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in ERROR_MARKERS)


# ---------- CLI smoke ----------

def _cli() -> int:
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--prediction", type=str, required=True,
                   help="текст ответа LLM (или путь к файлу)")
    p.add_argument("--prediction-file", action="store_true",
                   help="трактовать --prediction как путь")
    p.add_argument("--timeout", type=float, default=30.0)
    args = p.parse_args()

    pred = (Path(args.prediction).read_text(encoding="utf-8")
            if args.prediction_file else args.prediction)
    res = evaluate(pred, timeout_s=args.timeout)
    print(json.dumps({
        "score": res.score,
        "fail_reason": res.fail_reason,
        "raw_preview": json.dumps(res.raw, ensure_ascii=False)[:300],
    }, ensure_ascii=False, indent=2))
    return 0 if res.score >= 1.0 else 1


if __name__ == "__main__":
    raise SystemExit(_cli())
