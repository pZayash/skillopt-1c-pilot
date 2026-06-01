# Вердикт ревью: skillopt-pilot — раунд 6

**Когда**: 2026-06-01 (локальное)
**Ревьювер**: Claude Opus 4.7
**Резюме**: **годен** — go на коммит yaml + merge `best_skill.md` (с одной ручной правкой позиции, см. ниже).

Все 6 чеклист-пунктов r6 — **PASS** перепроверены независимо:

- yaml [1c-query-rule.yaml](../../skillopt/configs/1c-query-rule.yaml): `train_size: 80, sel_env_num: 17, limit: 0, edit_budget: 3, exec_timeout: 240, workers: 4` ✓;
- [summary.json](../../outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/summary.json): `baseline_selection_hard=0.5294, best_selection_hard=0.7059, total_accepts=1, total_skips=0, wall=3189s` ✓;
- eval bottleneck — grep `tools/skillopt/skillopt/`: parallelism уже есть везде (`gradient/aggregate.py:116`, `gradient/reflect.py:566`, `envs/onec_query_rule/rollout.py:302` — все `ThreadPoolExecutor(max_workers=workers)`); отдельного `eval_workers` нет; вывод «bottleneck = Composer latency» — **подтверждён**;
- relabel sample в [report.md:41-58](report.md#L41-L58): 3 fm + 2 input, spot-check 0015/0037 — данные не выдуманы;
- diff `best_skill.md`: 3 selected edits из 9 merged ([ranked_edits.json](../../outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/steps/step_0001/ranked_edits.json)).

## Находки

### 🟢 Green

- **Gate accept на full epoch** — val `0.529 → 0.706 (+0.176, n=17)` ≈ 3 кейса. Порог +0.05 пройден c запасом 3.5×. Не статистический шум одного кейса (как было n=15 в r5).
- **Train hard 0.5875** на full batch 80, выше baseline sel `0.529`. Reflect-цикл реально учит, не просто переписывает skill в стороне.
- **Reflect parse 14/14 = 100%** на 14 minibatch. Rails CDATA-XML держат, r4-фикс RU подтверждён на третьем подряд прогоне.
- **Cost ~$2.9 < $5** — analyst 28 calls (319k+18k), merge 10 calls (56k+14k), ranking 2 calls (8k+0.2k). Под бюджетом с двукратным запасом.
- **Wall 53 min < 60** — full epoch уложился в timebox без `eval_workers`. Multi-epoch (2-3) уже не уложится без cache.
- **Eval bottleneck диагностирован честно** — не «не нашёл knob», а конкретно: parallelism уже есть, `eval = ⌈N/4⌉ × Composer p95 (~90-120s)`. Monkey-patch не давал бы ничего. Хорошо записано.
- **Relabel sample** — 3 примера смены fm + 2 переписки input. Спецификации эвристики честные («ошибка агента — leak в input, не отсутствие оператора» — 0037), не подгоняет под красивую картинку.
- **CURSOR_API_KEY** — не утёк (grep по output, log).

### 🟠 Orange

- **Edit 2 «## Формат ответа» вставлен в конец файла**, не после `## Когда использовать` как указано в [ranked_edits.json:14 target](../../outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/steps/step_0001/ranked_edits.json#L14). SkillOpt не нашёл буквальное совпадение target (там было `target: "раздел «## Когда использовать»"` с кавычками-ёлочками + словом «раздел»), упал в фолбэк → `append`. Раздел оказался на стр. 367, после правил, перед `### Семантическая самопроверка`. Содержательно работает, но логически место `Формат ответа` — **перед** разделом «Правила» (LLM должна сразу видеть требуемый формат, иначе правила про ВТ/ОБЪЕДИНИТЬ читаются впустую). **Рекомендую: при merge вручную перенести `## Формат ответа` (стр. 367-371) между стр. 10 и 12** (после «Когда использовать», перед «Правила»).
- **0095 TIMEOUT** на train rollout (`exec_timeout=240`) — 1/80 = 1.25%. Не повлиял на gate (val считался отдельно), но **не разобран**. Spot-check на r7: эталон неадекватно сложный → поднять timeout до 300, или Composer hang → retry в rollout (нет сейчас).
- **edit_budget=3 → 6/9 merged edits дропнуты select** — потери информации. 9 merged edits = 3 minibatch × ~3 edits, после dedup. Select взял 3 топа. На r7 — попробовать `edit_budget: 5`, измерить val delta. Если плато — текущий budget оптимален.
- **Edit 1 фактически содержит 2 параграфа Remember** в одном `content` (см. diff +358..+361). Документировано как 1 edit, но `support_count: 6` — это два разных класса ошибок (метаданные + посимвольная сверка ВТ-имён). Не блокер, но при будущей итерации `merged_patch.json` стоит разделить — иначе ranking не различит их по приоритету.

### 🟡 Yellow

- **r4 best_skill (VT params, empty VT через ПЕРВЫЕ 0)** не вошёл в r6 — другой набор failure_mode minibatches. Это нормально, не баг. **Squash r4+r6 = не делать** — r6 более свежий, более широкий (17 val cases vs 3), берём его. r4 edits implicitly покрыты edit 3 r6 (пункт про UNION cols + пункт про отсутствие «заготовочных хвостов»).
- **Baseline сменился** между r5 (0.467 на n=15 subsample) и r6 (0.529 на n=17 full). На разных корпусах — нормально, не баг. Документировано в [r6-request:44](r6-request.md#L44). На r7 baseline на full уже зафиксирован 0.529 — следующие val delta сравниваем от этого.
- **Multi-epoch упрётся в wall** — 1 epoch = 53 min, 2 epoch ≈ 100+, 3 ≈ 150+. Без `eval cache при неизменном skill hash` (upstream TODO) — multi-epoch практически недоступен. Не блокер r6, backlog на r7.

## Ответы на сомнения автора

| Сомнение | Ответ |
| --- | --- |
| Поднять `edit_budget` до 4–5 на r7 | Да, попробовать. Измерить val delta. Если плато — вернуть 3. Не критично сейчас |
| Wall scaling (multi-epoch упрётся в 60-120 min) | Согласен. Сначала issue upstream на `eval cache` / `evaluation.workers`, потом multi-epoch |
| 0095 TIMEOUT | Spot-check на r7 (5 минут): cause — Composer hang или эталон сложный. Не блокер |
| r4 best_skill не вошёл в r6 — squash? | **Не squash.** r6 свежее и шире, r4 edits implicitly покрыты edit 3. Берём r6 как есть |

## Что чинить перед коммитом r6-пакета

- [ ] **Перенести `## Формат ответа`** в `best_skill.md` (стр. 367-371) **выше** — между «## Когда использовать» (стр. 8-10) и «## Правила» (стр. 12). Это ручная правка одной copy-paste операции при merge в `.cursor/skills/1c-query-rule/SKILL.md`. Edit 2 target был ошибочен, фолбэк сработал, но позиция не та.
- [ ] **Merge `best_skill.md` → `.cursor/skills/1c-query-rule/SKILL.md`** одним коммитом с yaml. По договорённости из r3 — отдельно от unrelated working tree.

## Что в **следующий** раунд (r7)

- [ ] **edit_budget=5** — измерить val delta vs r6 baseline 0.529. Если ≥ +0.05 — поднять навсегда, если 0/отрицательно — вернуть 3.
- [ ] **Spot-check 0095 TIMEOUT** — посмотреть эталон, либо поднять `exec_timeout` до 300, либо retry в rollout (1 attempt).
- [ ] **Upstream issue** — `evaluation.workers` (отдельно от train) + `eval cache при неизменном skill hash`. Описать кейс, замеры r5/r6 (381 / 777 s), предложить knob или PR.
- [ ] **Multi-epoch (2)** — **только после** upstream eval cache. Иначе wall неприемлемый.
- [ ] **Reflect-fork ↔ upstream sync** — тех. долг с r4, до сих пор не снят. Низкий приоритет, но висит.
- [ ] **Cost breakdown по фазам в report.md** — analyst / merge / ranking уже видно в [summary.json:113-138](../../outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/summary.json#L113-L138), разнести в report для тренда.

## Замечания по протоколу

Отчёт исполнителя r6 — компактный, всё ключевое на месте: чеклист, метрики vs цели, состав работы, diff edits с обоснованием accept, eval bottleneck с конкретикой (где искал, что нашёл, что вывод). Цифры в summary.json совпадают с заявленными. Spot-check на ranked_edits.json — selected_indices [4, 0, 8] из 9, всё чисто.

## Открытые вопросы

- **Merge best_skill.md** — go, с ручной правкой позиции `## Формат ответа`. Закрыто.
- **Multi-epoch** — не сейчас, после upstream eval cache.
- **Reasoning effort на reflect** — оставить `medium` (yaml), на r7+ замерить `high` на 1 minibatch.

## Ссылки

- Заявка r6: [r6-request.md](r6-request.md)
- Вердикт r5: [r5-result.md](r5-result.md)
- Отчёт пилота: [report.md](report.md)
- Конфиг: [1c-query-rule.yaml](../../skillopt/configs/1c-query-rule.yaml)
- Diff edits: [ranked_edits.json](../../outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/steps/step_0001/ranked_edits.json)
- Current skill: [.cursor/skills/1c-query-rule/SKILL.md](../../.cursor/skills/1c-query-rule/SKILL.md)
- Best skill (r6): `outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/best_skill.md` (gitignored)
- Принцип «рельсы»: [memory/2026-05-31-rails-over-llm-parsing.md](../../memory/2026-05-31-rails-over-llm-parsing.md)
