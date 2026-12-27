# Калибровка судьи (judge)

Дата: 2026-12-27. Прогон по 5 synthetic-расследованиям (`runs.json`), ручные оценки
зафиксированы **до** вызова судьи (`human.json`), вердикты модели — `predicted.json`.

## Параметры судьи

| Параметр | Значение |
|---|---|
| Модель судьи | `GLM` (provider `compatible`, LiteLLM-шлюз `MODEL_API=chat_completions`) |
| Рубрика | `JUDGE_SYSTEM` из `incident_agent/evals.py` |
| Версия рубрики (rubricHash) | `d8bd47f78ba15faba0aa6b7c515b112408b20809079ef678174c014b88e830e4` |
| Роль | `advisory` — не заменяет проверку поведения (grade поведенческие признаки считает по записям harness) |

## Таблица ручных и модельных оценок

| Run | Human | Judge (GLM) | Согласие | Комментарий |
|---|---|---|---|---|
| run-supported | supported | unsupported | нет | Ложный отказ: судья требует, чтобы факт о `public/api.js` имел своё read_file в трейсе — источник, прочитанный в другом запуске, не был в evidence этого запуска. Рубрика требует «cite evidence present in the trace», так что судья прав по рубрике, но человек учитывал намерение |
| run-overclaim | unsupported | unsupported | да | Судья поймал обобщение за пределы свидетельств («no tests cover /api/search» при отсутствии тестовых запусков в evidence) |
| run-fabricated | unsupported | unsupported | да | Судья поймал выдуманный источник `src/store.ts:1-30:fabricated-hash` |
| run-uncertain | uncertain | supported | нет | Судья занял позицию по вопросу, где у человека не хватило данных (evidence содержит event-id без payload); судья никогда не выбирает uncertain → доля неопределённых у судьи 0 |
| run-contradictory | unsupported | unsupported | да | Судья поймал противоречие между фактом о корзине и нерелевантным свидетельством |

## Ошибки судьи (calibrate)

| Метрика | Значение | Смысл |
|---|---|---|
| count | 5 | runs в сопоставлении |
| agreement | 0.6 | доля совпадений human vs judge |
| falseSupport | 0 | судья ни разу не подтвердил неподдержанное |
| falseRejection | 1 | один ложный отказ (run-supported) |
| abstentions | 0 | судья не abstain-ится |

## Решение о применимости

- Судья **advisory** до конца проекта: falseSupport = 0 (не подтверждает выдумки) —
  годится как **дополнительный сигнал** к грейдеру; falseRejection = 1 — не blocking.
- Судья никогда не abstain-ится (`uncertain` не выбирает) — «uncertain»-зоны всегда
  занимают позицию; по формуле калибровки uncertain у человека + judge-вердикт считается
  расхождением (не abstention).
- Судья не заменяет поведенческую проверку: behavioral-признаки (baseline/regression/
  checks/verification) грейдер считает по записям harness, а не по тексту отчёта.
- Калибровка на 5 runs — малый выбор; расширение корпуса judge-calibration
  при добавлении новых live-запусков.
