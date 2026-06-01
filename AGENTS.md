# AGENTS.md — SkillOpt пилот на 1C query-rule

Caveman формат. Для агента-наследника.

## 0. Что это за минуту

[SkillOpt](https://github.com/microsoft/SkillOpt) (microsoft, commit `4f3a9bc`) — оптимизация SKILL.md «градиентом по тексту»:
rollout → reflect → aggregate → rank → gate. Пилот применён к навыку
`1c-query-rule` (правила запросов 1С) на корпусе 120 кейсов из
конфигурации 1С:УНФ. Раунд r6 = full epoch 80/17, gate accept,
val 0.529→0.706, бюджет ~$2.9. Merge в `.cursor/skills/` коммитом
`ea76169abc`.

Цель документа — дать наследнику план на r7 и далее без cold-start.

## 1. Где исходники (основной репо, не этот)

Артефакты тут — копии. Основной репо: УНФ 2020 проект (ветка
`kpsr_dev_zayash`).

| Что | Путь в основном репо |
| --- | --- |
| Навык целевой | `.cursor/skills/1c-query-rule/SKILL.md` |
| Конфиг SkillOpt | `skillopt/configs/1c-query-rule.yaml` |
| Корпус кейсов | `skillopt/datasets/1c-query-rule/cases/` (120 json) |
| Split | `skillopt/datasets/1c-query-rule/split/{train,val,test}.txt` |
| Env adapter | `skillopt/envs/onec_query_rule/rollout.py` |
| Adapter Composer | `skillopt/adapters/cursor_composer.py` |
| Scorer | `skillopt/adapters/query_rule_scorer.py` |
| Скрипты сборки | `skillopt/scripts/{build_split,relabel_cases_llm,annotate_todo_cases}.py` |
| Майнер кейсов | `tools/skillopt-mine-cases/mine_query_rule.py` |
| Sync движка | `tools/skillopt-sync/sync.py` → `tools/skillopt/` (gitignored) |
| Sandbox bridge | `tools/sandbox/run.sh` |
| Outputs прогонов | `outputs/skillopt_onec_query_rule_gpt-5.5_*/` (gitignored) |
| Handoffs ревью | `handoffs/skillopt-pilot/rN-{request,result}.md` |
| Задание пилота | `docs/ai/skillopt-пилот-задание.md` |
| Канон датасета | `docs/ai/skillopt-датасеты.md` |

## 2. Цикл SkillOpt — что куда

```text
train batch (80) ──┐
                   ▼
              rollout.py  ─── ThreadPoolExecutor(workers=4)
                   │           │
                   │           └── Cursor Composer (sandbox bridge)
                   ▼
              minibatch (6) × 14 + tail
                   │
                   ▼
              analyst LLM (gpt-5.5 cursor_chat, workers=2)
                   │  ── reflect.py:566
                   ▼
              <patch>...<edit>...</edit></patch>   CDATA-XML
                   │
                   ▼
              merge (dedup, support_count)  ── aggregate.py:116
                   │
                   ▼
              rank (LLM, edit_budget=3)
                   │
                   ▼
              apply patch → best_skill.md (candidate)
                   │
                   ▼
              gate eval на val (17) ── ⌈17/4⌉ × Composer p95 ≈ 777 с
                   │
                   ▼
              accept if Δhard ≥ 0.05
```

## 3. Конфиг — расшифровка

[artifacts/1c-query-rule.yaml](artifacts/1c-query-rule.yaml):

| Ключ | Знач r6 | Смысл |
| --- | --- | --- |
| `model.backend` | `cursor_chat` | бэкенд для аналитика/мерж/ранк |
| `model.optimizer` | `gpt-5.5` | модель аналитика |
| `model.reasoning_effort` | `medium` | r7: измерить `high` на 1 minibatch |
| `model.target_backend` | `openai_chat` | целевая модель (Composer через cursor-sdk) |
| `train.num_epochs` | 1 | один проход; multi-epoch требует eval cache |
| `train.train_size` | 80 | весь train сплит |
| `train.batch_size` | 80 | =train_size → один шаг на эпоху |
| `gradient.minibatch_size` | 6 | размер пачки для analyst → 14 minibatch |
| `gradient.analyst_workers` | 2 | параллелизм аналитиков |
| `optimizer.learning_rate` | 3 | темп изменений; пока не трогали |
| `optimizer.edit_budget` | 3 | топ-K правок после ranking; r7: попробовать 5 |
| `evaluation.sel_env_num` | 17 | размер val |
| `env.exec_timeout` | 240 | таймаут на rollout одного кейса; 0095 упёрся |
| `env.workers` | 4 | параллелизм rollout |
| `env.limit` | 0 | без обрезки сплита |

## 4. Корпус — формат и сборка

### Формат кейса (JSON)

```json
{
  "id": "query-rule-0015",
  "skill": "1c-query-rule",
  "input": "бизнес-постановка, без слов языка запросов",
  "ground_truth": "ВЫБРАТЬ ...\nПОМЕСТИТЬ ВТ ...",
  "metadata": {
    "failure_mode": "вложенный запрос вместо ОБЪЕДИНИТЬ / только регистр",
    "source": "AccumulationRegisters/.../RecordSetModule.bsl:123",
    "split_hint": "train"
  }
}
```

### Pipeline сборки

1. **Mine** — `tools/skillopt-mine-cases/mine_query_rule.py --limit 120` →
   AST `conf/*.bsl`, извлекает `Запрос.Текст`.
2. **Annotate** — `skillopt/scripts/annotate_todo_cases.py` →
   regex `failure_mode` (топ-3 = 82% корпуса).
3. **Relabel** — `skillopt/scripts/relabel_cases_llm.py` (gpt-5.5
   cursor_chat, blacklist слов: `ВЫБРАТЬ ПОМЕСТИТЬ ПЕРВЫЕ ОБЪЕДИНИТЬ
   СОЕДИНЕНИЕ ВТ .Остатки .Обороты ЕстьNULL ВЫБОР`). Strict-mode + 3
   retry. Backup `cases.bak-YYYYMMDD/`.
4. **Split** — `skillopt/scripts/build_split.py` → `SHA1(id)%100` →
   70/15/15 → факт 80/17/23. Идемпотентно (id в JSON, не имя).

Кейсы 0001–0010 — ручные, золотой стандарт. Эвристика и LLM-relabel
калибровались на них.

## 5. Рельсы CDATA-XML — почему не JSON

JSON парсится плохо: модель ломает кавычки, экранирование. CDATA-XML
блоки парсятся регуляркой без JSON-парсера. Формат reflect-вывода:

```xml
<patch>
  <edit>
    <op>insert_after</op>
    <target><![CDATA[раздел «## Когда использовать»]]></target>
    <content><![CDATA[
## Формат ответа

Если задача просит текст запроса, ...
]]></content>
    <support_count>5</support_count>
    <source_type>failure</source_type>
  </edit>
</patch>
```

Аналогично relabel — `<case><input>...<failure_mode>...</case>`.

**Ловушка**: `target` ищется буквальным `str.find`. Кавычки-ёлочки и
форматирующие префиксы («раздел») в target → fallback в `append`. См.
[r6-result.md](artifacts/r6-result.md) о Edit 2.

## 6. Windows — sandbox bridge

Composer на Windows из Python = `WinError 10038`. Обход:

- запуск из Git Bash (`C:/Program Files/Git/usr/bin/bash.exe`);
- `_bash_for_subprocess()` находит bash;
- `cursor_chat` пишет запрос в `tmp/skillopt-cursor-chat/req-*.json`,
  читает ответ оттуда же;
- `tools/sandbox/run.sh` обёртка для всех Python-скриптов;
- `PYTHONUTF8=1` обязателен (SKILL.md в UTF-8 с кириллицей);
- `sync.py` нельзя в sandbox (нужен git на хосте) — стрелки `->` вместо
  `→` против cp1251 на Windows console.

## 7. Протокол ревью

Двусторонний канал executor ↔ reviewer через файлы
`handoffs/skillopt-pilot/rN-{request,result}.md`. См. навык
`/review` в основном репо. Reviewer (Claude Opus 4.7) **не коммитит** —
только пишет вердикт. Executor (Cursor agent) применяет правки и
коммитит.

Структура r6-request: фокус ревью + чеклист (PASS/FAIL) + метрики vs
цели + состав работы + сомнения.

Структура r6-result: вердикт (годен / не годен) + независимая проверка
чеклиста + находки (🟢/🟠/🟡) + ответы на сомнения + что чинить перед
коммитом + что в следующий раунд.

## 8. Грабли + фиксы

| Грабли | Фикс |
| --- | --- |
| Composer Windows `WinError 10038` | rollout через sandbox + Git Bash |
| `bash` не находится в subprocess | `_bash_for_subprocess()` → жёсткий путь |
| SKILL.md cp1251 → UnicodeDecodeError | `PYTHONUTF8=1` |
| `sync.py` Unicode на console | `->` вместо `→` |
| Edit `target` не найден буквально | fallback `append` → правка позиции вручную при merge |
| 1 кейс TIMEOUT (0095, 240с) | spot-check эталона / retry в rollout (r7) |
| `eval` 777 с — кажется sequential | parallelism уже есть; bottleneck = Composer latency, нужен `evaluation.workers` upstream |
| `edit_budget=3` дропает 6/9 merged | r7: попробовать 5, измерить val Δ |
| Cyrillic в URL markdown | НЕ percent-encode, IDE не откроет |
| Cursor API key утечка | `grep CURSOR_API_KEY` после прогона, не выводить в логах/событиях |

## 9. Воспроизводимость

В основном репо:

```bash
# 1. Sync движка SkillOpt
python tools/skillopt-sync/sync.py

# 2. Проверка окружения
bash tools/sandbox/run.sh python skillopt/scripts/verify_onec_env.py

# 3. Smoke (быстрая проверка цепи target → scorer)
bash tools/sandbox/run.sh python skillopt/scripts/smoke_target.py

# 4. Полный train r6 (53 мин)
PYTHONUTF8=1 .venv-skillopt/Scripts/python.exe \
  tools/skillopt/scripts/train.py \
  --config skillopt/configs/1c-query-rule.yaml
```

Output: `outputs/skillopt_onec_query_rule_gpt-5.5_YYYYMMDD_HHMMSS/`.

## 10. Бэклог r7 (приоритетно)

1. **edit_budget=5** — измерить val Δ vs r6 baseline 0.529. Если ≥+0.05 → поднять. Если 0/−  → вернуть 3.
2. **Spot-check 0095 TIMEOUT** — открыть кейс, оценить эталон vs `exec_timeout=240`. Решения: поднять до 300, retry 1 attempt, выкинуть из корпуса.
3. **Upstream issue** в [microsoft/SkillOpt](https://github.com/microsoft/SkillOpt) — отдельный `evaluation.workers` (не train) + eval cache при неизменном hash навыка. Замеры r5/r6 (381 / 777 с) приложить.
4. **Multi-epoch (2)** — только после upstream eval cache. Wall сейчас неприемлем (≈ 100+ мин).
5. **Reflect-fork ↔ upstream sync** — тех. долг с r4, до сих пор висит. Проверить, что наши локальные правки `reflect.py` ничего не ломают в upstream API.
6. **Cost breakdown по фазам в report.md** — analyst/merge/ranking уже видно в `summary.json:113-138`, разнести в report для тренда.

См. полный бэклог: [artifacts/r7-executor-brief.md](artifacts/r7-executor-brief.md).

## 11. Метрики оценки — ограничения

Метрика = `validate_query_post` MCP-сервера dev_dt: синтаксис + проверка
существования метаданных в живой ИБ. **Не оценивает**:

- семантическую эквивалентность ответа эталону;
- производительность запроса;
- правильность бизнес-логики (правильный запрос на неправильную задачу
  пройдёт валидацию).

Для семантики нужен второй scorer. r7+ задача.

## 12. Глоссарий

| Термин | Значение |
| --- | --- |
| **SkillOpt** | движок текстовой оптимизации SKILL.md, аналог градиентного спуска |
| **target** | целевая модель (Cursor Composer-2.5) |
| **rollout** | прогон target на кейсе → ответ |
| **scorer** | оценщик ответа (тут — validate_query_post MCP) |
| **reflect** | LLM-аналитик, генерирующий правки навыка |
| **analyst** | один экземпляр reflect на minibatch |
| **merge** | дедупликация правок из minibatch |
| **rank / select** | отбор top-K по support_count + покрытию |
| **gate** | принятие/отклонение нового навыка по Δ метрики на val |
| **edit_budget** | сколько правок ranking возьмёт (top-K) |
| **support_count** | сколько раз правка предложена разными аналитиками |
| **failure_mode** | классификация ошибки агента в кейсе (для аналитика) |
| **ВТ** | временная таблица в языке запросов 1С |
| **CFE** | расширение конфигурации 1С |
| **MCP** | Model Context Protocol — сервер с tools для агента |
| **dev_dt / prod_dt** | MCP-серверы dev/prod баз УНФ проекта |

## 13. Связь с основным репо

Этот выгруженный комплект — снимок на 2026-06-01. Для актуального
состояния — основной репо проекта, ветка `kpsr_dev_zayash`,
коммит `ea76169abc` (r6 merge) или новее.

Связанные навыки в `.cursor/skills/` основного репо:

- `/review` — протокол двустороннего ревью
- `/caveman` — стиль ответа агента
- `/handoff` — сжатие контекста для нового чата
- `/sandbox` — обёртка Python через Docker

См. также:

- [README.md](README.md) — статья для людей
- [scripts/README.md](scripts/README.md) — снимок скриптов пилота с кратким описанием
