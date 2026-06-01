# Бриф исполнителю: skillopt-pilot — финализация r6 + старт r7

**Когда**: 2026-06-01
**Автор**: Claude Opus 4.8 (инвентаризация + ревью состояния)
**База**: `kpsr_dev_zayash`, `24d754c614` + uncommitted yaml (r6)
**Вход**: вердикт [r6-result.md](r6-result.md) = **годен (go)**. Канон: [report.md](report.md), [docs/ai/skillopt-пилот-задание.md](../../docs/ai/skillopt-пилот-задание.md).

## Что уже сделано (инвентарь)

| Артефакт | Состояние |
| --- | --- |
| Датасет | **120** кейсов, split train 80 / val 17 / test 23 ([split/](../../skillopt/datasets/1c-query-rule/split/)) |
| Конфиг [1c-query-rule.yaml](../../skillopt/configs/1c-query-rule.yaml) | r6: `train_size 80, sel_env_num 17, limit 0, edit_budget 3, exec_timeout 240, workers 4`. **Uncommitted.** |
| r6 прогон | output `outputs/...20260601_005558/`, gate **accept** (val 0.529→0.706, +0.176, n=17), wall 53 min, cost ~$2.9 |
| `best_skill.md` | сгенерён (gitignored): `outputs/...20260601_005558/best_skill.md` |
| Ревью r6 | пройдено, 6/6 PASS, 1 ручная правка позиции |

**Ревью состояния (моё)**: цифры summary.json и ranked_edits.json сходятся с заявкой. Конвейер target→reflect→gate закрыт. Блокеров нет. Готово к merge.

**Грабли инвентаря:**

- Smoke-скрипты ([smoke.sh](../../skillopt/scripts/smoke.sh), [smoke_target.py](../../skillopt/scripts/smoke_target.py), [write_smoke_report.py](../../skillopt/scripts/write_smoke_report.py)) висят `M` в `git status`, но `git diff` пуст (фантом mtime, `core.filemode=false`). **В коммит r6 не включать.** Сбросить: `git checkout -- skillopt/scripts/smoke.sh skillopt/scripts/smoke_target.py skillopt/scripts/write_smoke_report.py`.
- Прочий working tree (`conf/`, `docs/ai/`, openspec `agent-dev-containers`/`rits-access-two-layers`, `research_код-как-спецификация.md`) — **не связан с пилотом**. По договорённости r3 коммитить отдельно. r6-пакет = только yaml + SKILL.md.

---

## Задача 1 — финализация r6: merge best_skill → SKILL.md + коммит

Merge `best_skill.md` в [.cursor/skills/1c-query-rule/SKILL.md](../../.cursor/skills/1c-query-rule/SKILL.md). Это **3 edit** ([ranked_edits.json](../../outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/steps/step_0001/ranked_edits.json), selected `[4,0,8]`) + **1 ручная правка позиции** (Orange из r6-result).

### Edit A (replace) — строка 361 SKILL.md

Заменить EN-строку:

```
**Remember**: Verify metadata attributes exist using `search_metadata` before writing queries.
```

на **два RU-абзаца** (точный текст — `best_skill.md:361-363`):

- `**Remember**: Перед написанием запроса проверь через search_metadata все… поля/измерения/ресурсы/перечисления; для регистра уточняй виртуальную таблицу (Остатки/Обороты/ОстаткиИОбороты)…`
- `**Remember**: Не выводи имена регистров/полей/ЗНАЧЕНИЕ(...) из смысла задачи; имя переданной ВТ — буквально; псевдонимы и имена ВТ сверять посимвольно.`

Строка `**Remember**: Используй инструмент syntaxcheck…` (SKILL.md:363) — **остаётся** после них.

### Edit B (insert «## Формат ответа») — ⚠ С РУЧНОЙ ПРАВКОЙ ПОЗИЦИИ

В `best_skill.md` блок `## Формат ответа` (строки 367-371) попал **в конец файла** — SkillOpt не нашёл target `раздел «## Когда использовать»` (кавычки-ёлочки + слово «раздел») → fallback `append`. Позиция неверная.

**Вставить `## Формат ответа` (2 абзаца, `best_skill.md:367-371`) между «## Когда использовать» (SKILL.md:8-10) и «## Правила» (SKILL.md:12).** LLM должна видеть формат до правил.

### Edit C (append «### Семантическая самопроверка после syntaxcheck»)

Добавить в **конец** SKILL.md (после блоков `**Remember**`) h3-список из 5 пунктов (`best_skill.md:373-379`): порядок колонок в `ОБЪЕДИНИТЬ ВСЕ`, полнота измерений при join, фильтр `&Регистратор`, без дублей-алиасов «изменение/перед записью», без хвостов после `;`.

> **Решение по orphan-h3**: `### Семантическая самопроверка` остаётся h3 в конце под блоками `**Remember**` (без явного родителя-h2). Ревьювер просил перенести **только** `## Формат ответа`. Оставь как есть — минимальная правка. Если markdownlint ругнётся на уровень заголовка — не повышай до h2, это финальный чеклист, а не раздел правил.

### Итоговая структура SKILL.md

```
# Правила…
## Когда использовать
## Формат ответа          ← перенесён сюда (Edit B)
## Правила
  … (без изменений) …
---
**Reference**: …
**Remember**: (RU #1)     ← Edit A
**Remember**: (RU #2)     ← Edit A
**Remember**: syntaxcheck
### Семантическая самопроверка после syntaxcheck   ← Edit C
```

### Проверка после merge

1. `git diff --stat .cursor/skills/1c-query-rule/SKILL.md` — ожидается ~+2.4 KB, рост строк.
2. `## Формат ответа` стоит **до** `## Правила`, не в конце.
3. EN-`Remember` про metadata исчез, два RU на месте.
4. `npx markdownlint .cursor/skills/1c-query-rule/SKILL.md` (без `rtk`).

### Коммит (ОДИН, после явного разрешения пользователя)

⚠ **Git: не коммить без явного разрешения пользователя** (CLAUDE.md). Сначала сбрось фантомные smoke-скрипты (см. грабли), потом:

```
rtk git add skillopt/configs/1c-query-rule.yaml .cursor/skills/1c-query-rule/SKILL.md
rtk git commit
```

Сообщение (draft):

```
feat(skillopt): r6 full-epoch accept, merge best_skill в 1c-query-rule

Конфиг пилота на полный сплит (train 80 / val 17, limit 0, edit_budget 3,
exec_timeout 240). Gate accept: val hard 0.529→0.706 (+0.176, n=17), wall 53 min.
Merge 3 reflect-edits в SKILL.md: RU-чеклист metadata/ВТ (replace),
раздел «Формат ответа» (сырой ВЫБРАТЬ, ПЕРВЫЕ 0), семантическая самопроверка
после syntaxcheck. «Формат ответа» вручную поднят выше «Правил».

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>
```

---

## Задача 2 — старт r7 (backlog из r6-result)

Приоритет сверху вниз. Каждый пункт оформить как обычно: прогон → заявка `r7-request.md` → вердикт.

1. **edit_budget=5** — поднять в yaml, прогнать full epoch, измерить val delta **vs зафиксированный baseline 0.529**. Если ≥ +0.05 — оставить навсегда; если 0/минус — вернуть 3. (r6: budget=3 отсёк 6/9 merged edits.)
2. **Spot-check `query-rule-0095` TIMEOUT** (5 мин) — открыть эталон кейса: причина = эталон неадекватно сложный (→ `exec_timeout 300`) или Composer hang (→ retry 1 попытка в [rollout.py](../../skillopt/envs/onec_query_rule/rollout.py), сейчас retry нет). 1/80 на r6, на gate не влиял.
3. **Upstream issue** — `evaluation.workers` (отдельно от train) + **eval cache при неизменном skill hash** (baseline кэшируется только при resume). Замеры: r5 eval 381 s / r6 eval 777 s. Без cache multi-epoch недоступен. Описать кейс, предложить knob или PR.
4. **Multi-epoch (2)** — **только после** upstream eval cache. Иначе wall 100-150 min неприемлем.
5. **Reflect-fork ↔ upstream sync** — тех. долг с r4, низкий приоритет, висит.
6. **Cost breakdown по фазам в report.md** — analyst / merge / ranking уже в [summary.json:113-138](../../outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/summary.json#L113-L138), разнести для тренда.
7. (опц.) **reasoning_effort `high`** на 1 minibatch reflect — замерить против текущего `medium`.

## Не делать

- **Squash r4+r6** — r6 свежее и шире (17 val vs 3); r4 edits implicitly покрыты edit C. Берём r6 как есть.
- Включать в r6-коммит unrelated working tree (`conf/`, openspec, research) и фантомные smoke-скрипты.
- `/db-load-*` и прямой `python`/`pip` на хосте — sandbox.

## Ссылки

- Вердикт r6: [r6-result.md](r6-result.md) · Заявка r6: [r6-request.md](r6-request.md)
- Отчёт: [report.md](report.md) · Конфиг: [1c-query-rule.yaml](../../skillopt/configs/1c-query-rule.yaml)
- Edits: [ranked_edits.json](../../outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/steps/step_0001/ranked_edits.json)
- best_skill: `outputs/skillopt_onec_query_rule_gpt-5.5_20260601_005558/best_skill.md` (gitignored)
- Рельсы: [memory/2026-05-31-rails-over-llm-parsing.md](../../memory/2026-05-31-rails-over-llm-parsing.md)
