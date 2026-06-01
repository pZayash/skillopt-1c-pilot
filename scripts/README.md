# scripts — снимок скриптов пилота

Снимок на коммит `ea76169abc` (2026-06-01). Для актуального состояния — основной репо проекта.

Скрипты тут НЕ запускаются как есть — зависят от структуры основного
репо (`tools/skillopt/`, `skillopt/datasets/`, `.cursor/skills/`,
`tools/sandbox/`, `.cursor/mcp.json` с JWT). Снимок нужен как **референс
кода**: что чем делалось, как организованы рельсы, как обходился Windows.

## Структура

```text
scripts/
├── dataset/   — сборка корпуса (mine → annotate → relabel → split)
├── tools/     — синхронизация upstream движка + майнер
├── adapters/  — target/optimizer/scorer
├── env/       — env adapter SkillOpt: rollout, reflect, dataloader, excerpt
└── smoke/     — smoke-тесты этапов и sandbox-bridge для Windows
```

## dataset/ — сборка корпуса

| Файл | Назначение |
| --- | --- |
| [annotate_todo_cases.py](dataset/annotate_todo_cases.py) | Черновая разметка `input`/`failure_mode` по regex на `ground_truth`. Не трогает уже размеченные поля. Цикл 7/2/1 для `split_hint`. |
| [relabel_cases_llm.py](dataset/relabel_cases_llm.py) | LLM-релейблинг через `cursor_chat` (gpt-5.5, reasoning low). Переписывает `input` как бизнес-постановку без слов языка запросов (blacklist `ВЫБРАТЬ/ПОМЕСТИТЬ/ОБЪЕДИНИТЬ/ВТ/.Остатки/.Обороты/...`). Rails: XML `<case>` с CDATA. Retry 3× при попадании blacklist. Backup `cases.bak-YYYYMMDD/`. |
| [build_split.py](dataset/build_split.py) | Детерминированный split `SHA1(case_id) % 100 → 70/15/15`. Идемпотентно: id хранится в JSON, переименование файла не ломает разделение. |

## tools/ — upstream + майнер

| Файл | Назначение |
| --- | --- |
| [mine_query_rule.py](tools/mine_query_rule.py) | Майнер кейсов: AST `conf/**/*.bsl`, извлечение `Запрос.Текст = "ВЫБРАТЬ ..."`. `input = TODO` (заполняется отдельно). Источник = путь BSL + строка. |
| [sync.py](tools/sync.py) | Синхронизация [microsoft/SkillOpt](https://github.com/microsoft/SkillOpt) → `tools/skillopt/` (gitignored). `git clone --depth 1` + `git pull --ff-only`. Sentinels-проверка ключевых файлов upstream. Запись `last-sync.json`. |

## adapters/ — backend-обёртки

| Файл | Назначение |
| --- | --- |
| [cursor_composer.py](adapters/cursor_composer.py) | **Target-адаптер** = Cursor Composer-2.5 standard через `cursor-sdk`. Запускается на хосте в venv (НЕ в sandbox). Контракт SkillOpt: `prompt → response`. |
| [cursor_chat.py](adapters/cursor_chat.py) | **Optimizer-адаптер** = gpt-5.5 через Cursor Agent SDK. Контракт `chat_optimizer` (как azure_openai). Reflect-парсинг = XML `<patch>` + `extract_patch()`, не JSON-mode. На Windows — sandbox file-bridge `tmp/skillopt-cursor-chat/*.json`. |
| [query_rule_scorer.py](adapters/query_rule_scorer.py) | **Scorer**: `evaluate(prediction, ground_truth) → 0..1`. Фаза 1 = `validate_query_post` MCP `dev_dt` (синтаксис + метаданные). Фаза 2 (TODO) = `query_post` + сравнение result-set ↔ семантика. JWT из `.cursor/mcp.json`. |

## env/ — env adapter SkillOpt

`skillopt/envs/onec_query_rule/` — реализация контракта `EnvAdapter`.

| Файл | Назначение |
| --- | --- |
| [adapter.py](env/adapter.py) | Точка входа: `EnvAdapter` → `dataloader` + `run_batch`. |
| [dataloader.py](env/dataloader.py) | Чтение `skillopt/datasets/1c-query-rule/split/{train,val,test}.txt`. Контракт `SplitDataLoader`. |
| [rollout.py](env/rollout.py) | Параллельный rollout `ThreadPoolExecutor(workers=4)` → Composer → `validate_query_post`. Возврат trajectories. Узкое место evaluation — тут. |
| [reflect.py](env/reflect.py) | Аналитик: формирование reflect-промпта (excerpt skill + failure_mode + trajectory), парсинг XML `<patch>`. |
| [skill_excerpt.py](env/skill_excerpt.py) | Детерминированный excerpt SKILL.md ≤ max_tokens. Стратегия A+B+C: (A) якорь `## {failure_mode}` → раздел + intro; (B) score заголовков `##` vs failure_mode; (C) fallback sliding window. |

## smoke/ — проверки и sandbox-bridge

| Файл | Назначение |
| --- | --- |
| [verify_onec_env.py](smoke/verify_onec_env.py) | Smoke env: dataloader + один rollout без train. Первое, что запускается после `sync.py`. |
| [smoke_target.py](smoke/smoke_target.py) | Шаг 3 smoke: один rollout `CursorComposerTarget`. Только из sandbox. |
| [smoke_optimizer.py](smoke/smoke_optimizer.py) | Smoke gpt-5.5 через `cursor_chat`. 20 reflect-промптов. Метрики: parse success, p95 latency, cost estimate. |
| [smoke_excerpt.py](smoke/smoke_excerpt.py) | Stress-test `excerpt_skill` на раздутом SKILL ~30k tok. Проверка стратегий A/B/C. |
| [build_smoke_optimizer_prompts.py](smoke/build_smoke_optimizer_prompts.py) | Сборка 20 reflect-промптов из артефактов пилота (`outputs/...`). Только реальные trajectories, не выдумывает. |
| [sandbox_cursor_chat_one.py](smoke/sandbox_cursor_chat_one.py) | Один вызов `cursor_chat` в sandbox. Bridge JSON file ↔ stdin/stdout. |
| [sandbox_rollout_one.py](smoke/sandbox_rollout_one.py) | Один rollout Composer в sandbox. Bridge для Windows (`WinError 10038` обход). |
| [write_smoke_report.py](smoke/write_smoke_report.py) | Сборка `handoffs/skillopt-smoke/report.md` из результатов `smoke.sh`. |

## Связь с pipeline

Шаги пилота → скрипты:

1. **Sync движка** → `tools/sync.py`
2. **Майнинг корпуса** → `tools/mine_query_rule.py`
3. **Аннотация эвристикой** → `dataset/annotate_todo_cases.py`
4. **LLM-релейблинг** → `dataset/relabel_cases_llm.py` (через `adapters/cursor_chat.py`)
5. **Split** → `dataset/build_split.py`
6. **Verify env** → `smoke/verify_onec_env.py`
7. **Smoke target/optimizer/excerpt** → `smoke/smoke_*.py`
8. **Train** → upstream `tools/skillopt/scripts/train.py` (НЕ в этом снимке) использует `env/adapter.py` → `env/rollout.py` (`adapters/cursor_composer.py` + `adapters/query_rule_scorer.py`) + `env/reflect.py` (`adapters/cursor_chat.py`) + `env/skill_excerpt.py`

## Замечания по безопасности

- `cursor_chat.py` — НЕ логировать `CURSOR_API_KEY` в исключениях/stdout.
- `query_rule_scorer.py` — JWT для MCP `dev_dt` из `.cursor/mcp.json`, не commit'ить значения.
- `relabel_cases_llm.py` — backup перед перезаписью; sandbox bridge файлы `tmp/skillopt-cursor-chat/*.json` могут содержать содержимое кейсов (бизнес-данные), считаются временными.

См. [AGENTS.md](../AGENTS.md) §6 (Windows sandbox), §11 (метрики).
