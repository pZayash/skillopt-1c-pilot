# Заявка на ревью: skillopt-pilot — раунд 6

**Когда**: 2026-06-01 01:53 (локальное)
**Ветка / коммит**: `kpsr_dev_zayash`, база `24d754c614` + **uncommitted** r6 (yaml)
**Change**: нет change
**Статус работы**: закончено

## Фокус ревью

1. Full epoch 80/17/23 без `limit` — gate не skip, val delta статистически значим?
2. Eval bottleneck — sequential или Composer latency?
3. Relabel sample 3+2 в [report.md](report.md).
4. Diff `best_skill.md` — merge/reject по edits.

## Чеклист r6

| Пункт | Статус | Комментарий |
| --- | --- | --- |
| Full epoch, gate не skip | **сделано** | **accept** 1/0/0 |
| Eval bottleneck | **документировано** | parallel уже есть; bottleneck = Composer |
| Relabel sample report.md | **сделано** | 3 fm + 2 input |
| Diff best_skill + рекомендация | **сделано** | 3 edits, 3 accept-кандидата |
| outputs/tmp gitignore | **да** | без изменений |
| CURSOR_API_KEY не утёк | **да** | grep log — пусто |

## Метрики train r6 vs цели

| Метрика | Цель | Факт | PASS |
| --- | --- | --- | --- |
| Train hard после step | > baseline | **0.5875** (batch 80; baseline sel **0.5294**) | ✓ |
| Val hard после | ≥ baseline + 0.05 | **0.5294→0.7059** (+0.176, n=17) | ✓ |
| Reflect parse | ≥90% | **100%** (14/14 minibatch → edits) | ✓ |
| Reflect cost (1 epoch) | ≤$5 | **~$2.9** est. (analyst+merge+rank tokens) | ✓ |
| Gate | accept/reject | **accept** | ✓ |
| Wall total | ≤60 min | **53.2 min** (3189 s) | ✓ |

output: `outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558`

Timing step 1: rollout **2044 s**, reflect **209 s**, aggregate **139 s**, eval **777 s** (17 sel).

**Заметки прогона:**

- Train rollout: 79/80 + **1 TIMEOUT** (`query-rule-0095`, exec_timeout=240).
- Baseline sel **0.529** на полном val (17) vs r5 smoke **0.467** на subsample 15 — другой корпус, не сравнивать напрямую.
- Val +0.176 >> +0.05 порога — reflect на 80 train не выглядит шумом n=15.

## Состав работы

### Правки

- [1c-query-rule.yaml](../../skillopt/configs/1c-query-rule.yaml) — train 80, sel 17, `limit: 0`, `edit_budget: 3`, `exec_timeout: 240`

### Артефакты (gitignored)

- output: `outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/`
- diff: [tmp/skill_r6.diff](../../tmp/skill_r6.diff)
- log: `tmp/pilot_train_r6.log`

## Eval bottleneck

| | r5 (15 sel) | r6 step (17 sel) |
| --- | --- | --- |
| evaluate_s | 381 s | **777 s** |
| workers | 4 | 4 |
| s/кейс (effective) | ~25 | ~46 |

**Поиск upstream:** grep `tools/skillopt/skillopt/` — отдельного `eval_workers` **нет**. Baseline + gate eval → `adapter.rollout` → `run_batch` → `ThreadPoolExecutor(workers=4)` ([rollout.py](../../skillopt/envs/onec_query_rule/rollout.py)).

**Вывод:** не sequential SkillOpt. Wall = ⌈N/4⌉ волн × p95 Composer (~90–120 s/волна). Monkey-patch не делали — ускорение ≥2× без снятия Composer latency нереалистично.

**Upstream TODO:** `evaluation.workers` (отдельно от train), skip re-eval sel при том же skill hash (baseline cache есть только для resume).

## Diff `best_skill.md` — 3 edits

Diff: +2376 байт, 3 блока ([ranked_edits.json](../../outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/steps/step_0001/ranked_edits.json)).

| # | Edit | Рекомендация | Обоснование |
| --- | --- | --- | --- |
| 1 | **replace** EN `Remember` metadata → RU расширенный чеклист `search_metadata`, ВТ, поля, псевдонимы | **accept** | RU ✓; специфично 1С ✓; расширяет одну строку, не дубль разделов |
| 2 | **insert** `## Формат ответа` — сырой `ВЫБРАТЬ`, без BSL-обёртки, `ПЕРВЫЕ 0` для пустого набора | **accept** | Закрывает класс ошибок «ответ = модульный код»; не противоречит существующим § |
| 3 | **append** `### Семантическая самопроверка после syntaxcheck` — UNION cols, измерения, &Регистратор, алиасы | **accept** | Частичный overlap с §ОБЪЕДИНИТЬ (performance), но угол **семантики post-syntaxcheck** — дополняет, не contradicts |

**Reject-кандидаты:** 0 из применённых. 6/9 merged edits отсечены select (budget=3) — см. открытые вопросы.

**Merge в `.cursor/skills/`:** рекомендация **условный accept** после вердикта r6-result (gate accept, val +17.6 pp на n=17).

## Бюджет r6

| Статья | Факт |
| --- | --- |
| Optimizer reflect (est.) | **~$2.9** |
| Target Composer rollout | не биллится (sandbox) |
| **Итого r6** | **< $5** |

## Сомнения / открытые вопросы

1. **edit_budget=3** — reflect сгенерировал 9 merged edits, select взял 3. Поднять до 4–5 на r7?
2. **Wall scaling** — 1 epoch = 53 min; 2–3 epoch упрётся в лимит 60–120 min без eval cache.
3. **0095 TIMEOUT** — один train-кейс; не влиял на gate, но стоит spot-check эталон/сложность.
4. **r4 best_skill** (VT params, empty VT) **не** вошёл в r6 diff — другой набор патчей; merge обоих = ручной squash?

## Ссылки

- Канон: [docs/ai/skillopt-пилот-задание.md](../../docs/ai/skillopt-пилот-задание.md)
- r5 вердикт: [r5-result.md](r5-result.md)
- report: [report.md](report.md)
