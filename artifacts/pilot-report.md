# SkillOpt пилот report

Отчёт постановщику по [docs/ai/skillopt-пилот-задание.md](../../docs/ai/skillopt-пилот-задание.md).
Smoke: [handoffs/skillopt-smoke/report.md](../skillopt-smoke/report.md).

## Окружение

| Параметр | Значение |
| --- | --- |
| Дата прогона | 2026-05-31 |
| Ветка | `kpsr_dev_zayash` |
| Коммиты пилота | `24d754c614` (r5), r6 uncommitted |
| Upstream SkillOpt | `4f3a9bc` ([tools/skillopt-sync/last-sync.json](../../tools/skillopt-sync/last-sync.json)) |
| Target | Cursor Composer-2.5 standard (`cursor-sdk` 0.1.6), rollout через **sandbox** на Windows |
| Optimizer/reflect | **cursor_chat** gpt-5.5 (r4d), ранее Azure не вызывался |
| MCP scorer | `dev_dt` `validate_query_post`, хост `127.0.0.1` |
| venv | `.venv-skillopt` (Python 3.12), `PYTHONUTF8=1` для чтения SKILL.md |

## Датасет

| Метрика | Значение |
| --- | --- |
| Кейсов | **120** (`query-rule-0001..0120`) |
| Split (hash SHA1) | train **80** / val **17** / test **23** |
| Пилот `limit: 30` (r5) | dataloader обрезает сплиты до 30 → train 30, val 17 |
| Full epoch (r6) | `limit: 0`, train 80 / sel 17 |
| Разметка 0001–0010 | ручная |
| 0011–0120 | **LLM relabel** 2026-05-31 ([relabel_cases_llm.py](../../skillopt/scripts/relabel_cases_llm.py)), backup `cases.bak-20260531/` |

**Топ `failure_mode` (120):**

| N | failure_mode |
| --- | --- |
| 47 | вложенный запрос вместо ОБЪЕДИНИТЬ / только регистр |
| 27 | нет ПЕРВЫЕ 0 / не ПОМЕСТИТЬ пустую ВТ |
| 24 | расход без минуса / без ВЫБОР по ВидДвижения |
| 8 | неверные поля / псевдонимы таблицы |
| 7 | обороты вместо остатков / неверный виртуальный регистр |
| остальные | по 1–2 |

## Relabel sample (r5)

LLM-relabel 110 кейсов: **12.7%** смена `failure_mode` ([relabel_full.json](relabel_full.json)).

### Смена failure_mode (3 примера)

| id | Было (эвристика) | Стало (LLM) | Почему эвристика не права |
| --- | --- | --- | --- |
| **0037** | «нет ПЕРВЫЕ 0 / не ПОМЕСТИТЬ пустую ВТ» | «не описывать как создание пустой таблицы» | Эталон — `ПЕРВЫЕ 0` + `ПОМЕСТИТЬ`; ошибка агента — leak «пустая ВТ» в input, не отсутствие оператора |
| **0042** | «расход без минуса / без ВЫБОР по ВидДвижения» | «расход без минуса / без учета вида движения» | Точнее для бизнес-formulation без слова «ВЫБОР» в input |
| **0090** | «нет ПЕРВЫЕ 0 / не ПОМЕСТИТЬ пустую ВТ» | «ожидается пустая заготовка структуры движений» | Фокус на семантике «заготовка полей», не на синтаксисе `ПЕРВЫЕ 0` |

### Перепись input (2 примера)

| id | Δ длины | Было (фрагмент) | Стало (смысл) |
| --- | --- | --- | --- |
| **0015** | 207→507 (+145%) | «Собрать **ВТ**… **ОБЪЕДИНИТЬ ВСЕ**, не подзапрос» | Бизнес: сопоставить строки перед записью (−1) и движения регистра (+1), группировка, сертификаты, `ИМЕЮЩИЕ` ≠ 0 — без операторов |
| **0064** | 188→565 (+200%) | «Собрать **ВТ**… **ОБЪЕДИНИТЬ ВСЕ**» | Бизнес: сопоставить `ДвиженияЗапасыПередЗаписью` с текущими движениями, знак приход/расход, группировка, фильтр ненулевых изменений |

## Eval bottleneck

| Факт | Значение |
| --- | --- |
| r5 step eval | **381 s** / 15 кейсов, `workers=4` |
| r6 step eval | **777 s** / 17 кейсов, `workers=4` |
| r5 train rollout | **268 s** / 30 кейсов, `workers=4` |
| Отдельный `eval_workers` в upstream | **нет** — baseline + gate eval идут через тот же `adapter.rollout` → `run_batch` |
| Параллелизм | `ThreadPoolExecutor(max_workers=4)` в [rollout.py](../../skillopt/envs/onec_query_rule/rollout.py) |

**Вывод:** «sequential» — иллюзия wall-time. Eval = ⌈N/workers⌉ волн × latency Composer (~90 s/волна при r5). Ускорение ≥2× monkey-patch не даст — bottleneck в **Composer rollout**, не SkillOpt loop.

**Рекомендация upstream:** опциональный `evaluation.workers` (отдельно от train) + кэш sel_cache при неизменном skill hash (baseline уже кэшируется между resume).

## Прогон (r6 — full epoch)

| Параметр | Значение |
| --- | --- |
| output_dir | `outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558` |
| Корпус | train **80**, val sel **17**, workers 4, `limit: 0` |
| Длительность | **3189 с** (~53 min) |
| Gate | **ACCEPT** — val hard **0.706** > baseline **0.529** (+0.176) |
| accept / reject / skip | **1 / 0 / 0** |
| Reflect | 14/14 minibatch → edits; parse **100%** |
| Optimizer est. | **~$2.9** |
| Train batch hard | **0.588** (79/80 + 1 timeout) |

Timing step 1: rollout 2044 s, reflect 209 s, aggregate 139 s, eval 777 s.

## Прогон (r5 — expanded corpus)

| Параметр | Значение |
| --- | --- |
| output_dir | `outputs/skillopt_onec_query_rule_gpt-5.5_20260601_000524` |
| Корпус | train 30, val sel 15, workers 4 |
| Длительность | **846 с** (~14 min) |
| Gate | **ACCEPT** — val hard 0.600 > 0.467 |
| accept / reject / skip | **1 / 0 / 0** |
| Reflect | 6/6 minibatch → edits; parse **100%** |
| Optimizer est. | **~$0.60** |

## Прогон (r4d — cursor_chat, n=5)

| Параметр | Значение |
| --- | --- |
| Команда | `.venv-skillopt/Scripts/python.exe tools/skillopt/scripts/train.py --config skillopt/configs/1c-query-rule.yaml` |
| output_dir | `outputs/skillopt_onec_query_rule_gpt-5.5_20260531_231930` |
| Длительность | **662 с** wall |
| Эпохи | 1, steps=1 |
| Gate epoch1 | **ACCEPT** — val hard 1.0000 > baseline 0.6667 |
| accept / reject / skip | **1 / 0 / 0** |
| Reflect | 3/3 minibatch → edits; aggregate+select → 2 edits applied |

Конфиг: [skillopt/configs/1c-query-rule.yaml](../../skillopt/configs/1c-query-rule.yaml) — `optimizer_backend: cursor_chat`, `cursor_chat_timeout_s: 120`.

### Прогон (r1 — без reflect, для сравнения)

| Параметр | Значение |
| --- | --- |
| output_dir | `outputs/skillopt_onec_query_rule_gpt-5.5_20260531_124728` |
| Длительность | **~273 с** |
| Gate | **skip** — Azure endpoint не настроен |
| accept / reject / skip | 0 / 0 / **1** |

## Метрики (r4d)

### Selection (val), hard accuracy

| Фаза | hard | soft | Примечание |
| --- | --- | --- | --- |
| Baseline (3 кейса) | **0.67** | 0.67 | 0006✓ 0007✓ 0010✗ |
| Train batch (5) | **0.20** | 0.20 | pass: query-rule-0004 |
| После step 1 (best) | **1.00** | — | 0006✓ 0007✓ 0010✓ |

## Бюджет (r6)

| Статья | Факт |
| --- | --- |
| Full epoch reflect (cursor_chat) | **~$2.9** |
| Eval bottleneck analysis | $0 |
| **Итого r6** | **< $5** |

## Бюджет (r5)

| Статья | Факт |
| --- | --- |
| LLM relabel 110 кейсов | **~$0.85** |
| Train reflect (cursor_chat) | **~$0.60** |
| Excerpt stress | $0 |
| **Итого r5** | **~$1.45** |

## Бюджет (r4d)

| Статья | Оценка USD | Факт |
| --- | --- | --- |
| Target (Composer rollout) | &lt; $0.05 | ~$0.02 (estimated) |
| Optimizer cursor_chat (reflect+merge+rank) | ≤ $0.50 | **~$0.19** (25k in / 2.3k out est.) |
| **Итого r4d** | &lt; $5 | **&lt; $0.25** |

## Diff SKILL.md (r4d)

`best_skill.md` vs [.cursor/skills/1c-query-rule/SKILL.md](../../.cursor/skills/1c-query-rule/SKILL.md): **+1578 байт**.

- Replace: расширенная проверка metadata/objects/VT перед запросом.
- Append: запрет пустых `(, )` в параметрах VT; пустая ВТ через `ПЕРВЫЕ 0` + реальный источник.

Артефакт: `outputs/...231930/best_skill.md` (не применён в repo — ждём вердикт).

## Reflect-патчи (топ-3, r4d)

| # | Minibatch | Edits | Тема |
| --- | --- | --- | --- |
| 1 | fail_000 (3 trajs) | 2 | metadata/VT — не выдумывать поля |
| 2 | fail_001 (1 traj) | 2 | VT params; empty VT через ПЕРВЫЕ 0 |
| 3 | succ_000 (0004) | 1 | checklist остатков (не вошёл в final select) |

Final select (budget=2): 2 failure-driven edits → [ranked_edits.json](../outputs/skillopt_onec_query_rule_gpt-5.5_20260531_231930/steps/step_0001/ranked_edits.json).

## Прогон (legacy r1 — baseline таблица)

### Selection (val), hard accuracy

| Фаза | hard | soft mean | Примечание |
| --- | --- | --- | --- |
| Baseline (3 кейса: 0006, 0007, 0010) | **0.00** | 0.00 | все validate fail |
| Train batch (5 кейсов) | **0.20** (1/5) | 0.20 | единственный pass: **query-rule-0004** |
| После эпохи (best step 0) | **0.00** | — | skill не обновлялся |

### Train batch по кейсам

| id | hard | fail_reason (кратко) |
| --- | --- | --- |
| query-rule-0004 | **1** | validate OK (остатки МП + параметр виртуальной таблицы) |
| query-rule-0001 | 0 | нет `ПЕРВЫЕ 0`, поле `Карта` vs `БонуснаяКарта` |
| query-rule-0002 | 0 | поле `Замещение` vs `&Замещение` в эталоне |
| query-rule-0003 | 0 | неверные поля регистра (Партнер и др.) |
| query-rule-0005 | 0 | неверное имя регистра `ВзаиморасчетыМП` |

Composer **отвечал** на все 8 rollout (5 train + 3 val baseline); провал — синтаксис/метаданные в dev_dt, не пустой ответ. Gate **skip** — reflect не вызывался (Azure).

## Решение (r4d)

| Вопрос | Рекомендация |
| --- | --- |
| Принять `best_skill.md`? | **Условно да** — gate accept, val 3/3; но n мало, Composer нестабилен между прогонами |
| Конвейер target→reflect→gate | **Годен** — cursor_chat backend закрыт |
| Следующий шаг | LLM-annotate 0011–0120, полный split, снять `limit: 5` |

## Грабли и фиксы в сессии

| Проблема | Фикс |
| --- | --- |
| Composer на Windows `python.exe` — WinError 10038 | Rollout через `sandbox_rollout_one.py` + Git Bash |
| `bash` в subprocess не находился | `_bash_for_subprocess()` → `C:/Program Files/Git/usr/bin/bash.exe` |
| UTF-8 SKILL.md на Windows | `PYTHONUTF8=1` при train |
| `sync.py` UnicodeEncodeError cp1251 | стрелки `->` вместо `→` |
| Reflect/optimizer | **решено r4** — `cursor_chat` + sandbox file-bridge |
| cursor_chat sandbox на Windows | `_repo_root`, Git Bash, JSON через `tmp/skillopt-cursor-chat/*.json` |

## Excerpt stress (r5)

Bloated SKILL ~10k tok: **7/7** failure_mode → strategy A/B, ≤4000 tok.  
Артефакт: [smoke_excerpt_results.json](smoke_excerpt_results.json).

## Следующий шаг

1. Вердикт r6-result → коммит yaml + merge `best_skill.md`?
2. Upstream: eval cache / `evaluation.workers`.
3. edit_budget 4–5 или multi-epoch с wall-budget.

## Optimizer smoke (r3)

Прогон: `PYTHONUTF8=1 .venv-skillopt/Scripts/python.exe skillopt/scripts/smoke_optimizer.py`
(на Windows автоматически re-exec в `tools/sandbox/run.sh`).

| Метрика | Цель | Факт | PASS/FAIL |
| --- | --- | --- | --- |
| Parse success rate | ≥ 95% | **100%** (20/20) | PASS |
| p95 latency | ≤ 60s | **20.2s** | PASS |
| Tool-calls = 0 | да | **0** | PASS |
| Стоимость 20 прогонов | < $1 | **$1.15** (est. tokens) | FAIL |
| Решение go/no-go | go | **go** (с оговоркой: урезать skill в prompt) | conditional |

Детали:

- Артефакт: [handoffs/skillopt-pilot/smoke_optimizer_results.json](smoke_optimizer_results.json)
- Промпты: `skillopt/scripts/smoke_optimizer_prompts/` (из пилота `outputs/...124728/`)
- Экстрактор: XML `<patch>` + `extract_patch()` в [cursor_chat.py](../../skillopt/adapters/cursor_chat.py)
- Usage: SDK не отдал billing tokens → `_estimate_usage` (помечено `estimated: true`)
- Стоимость: `(181269×5 + 8132×30)/1e6 = $1.15`; потолок $2 не превышен
- **Статус**: реализовано в r4 — см. секцию «Прогон (r4d)»

## Артефакты

- r4d: `outputs/skillopt_onec_query_rule_gpt-5.5_20260531_231930/`
- r1: `outputs/skillopt_onec_query_rule_gpt-5.5_20260531_124728/`
- Логи: `tmp/pilot_train_r4d.log`, `tmp/pilot_train3.log`
- Заявки: [r4-request.md](r4-request.md), [r3-request.md](r3-request.md), [r1-request.md](r1-request.md)
