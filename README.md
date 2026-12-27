# Оценка и улучшение агента

[![hexlet-check](https://github.com/kseniya-glav/agent-engineering-project-457/actions/workflows/hexlet-check.yml/badge.svg)](https://github.com/kseniya-glav/agent-engineering-project-457/actions)

Соберите корпус инцидентов, независимые грейдеры и раннер эвалов своего агента. Сопоставьте модельного судью с ручными оценками и проверьте два изменения агента в воспроизводимых экспериментах.

Учебный проект Хекслета: https://ru.hexlet.io/programs/agent-engineering


## Стек

- Python 3.14, OpenAI Agents SDK (`openai-agents`), FastAPI, pytest, ruff, uv
- Перенесённый агент из проекта «Агент разбора инцидентов» (`agent-engineering-project-453`)
- Docker (в образе также Node 26 + pnpm для приложения incident-lab)

## Установка

```bash
git clone https://github.com/kseniya-glav/agent-engineering-project-457.git
cd agent-engineering-project-457
make setup
```

Переменные окружения:

- `OPENAI_API_KEY` — ключ модели (или `MODEL_API_KEY` + `MODEL_BASE_URL` для compatible-провайдера);
- `MODEL_ID` — идентификатор модели;
- `GH_PAT` — fine-grained GitHub token; передаётся только коду публикации, в контекст модели не попадает.

## Использование

### 1. Приложение и воспроизведение ошибки

Приложение — incident-lab (Node 26 + pnpm). Шаблон: https://github.com/hexlet-components/incident-lab

```bash
git clone https://github.com/hexlet-components/incident-lab.git && cd incident-lab
pnpm install --frozen-lockfile --ignore-scripts
pnpm start          # порт 8080, release = SHA коммита ef1cf9c5 (baseSha корпуса)
# ошибка: curl "http://127.0.0.1:8080/api/search?query=Книга" → 500
# (клиент шлёт ?query=, сервер читает q: src/search.ts:5)
```

### 2. Запуск агента

HTTP-сервер по контракту `docs/contracts.md` (`POST /check`, операции `ingest`, `tools`, `investigate`, `publish_issue`, `run`, `grade`, `suite`, `compare`, `calibrate`, `judge`):

```bash
make start   # HOST/PORT, по умолчанию 0.0.0.0:8080, GET /health
```

Полный проход агента (событие → расследование → issue → исправление → проверки → PR → CI):

```bash
export OPENAI_API_KEY=sk-...   # настоящая модель (или MODEL_API_KEY + MODEL_BASE_URL)
export GH_PAT=github_pat_...   # только код публикации, в контекст модели не попадает
uv run python -m incident_agent run examples/run-input.json --phase repair --state-path var/state.json
```

Режимы: `--phase investigate|repair|ci`, `--state-path var/state.json`, `--dry-run`.
Совместимый провайдер (LiteLLM-шлюз): `MODEL_API_KEY`, `MODEL_BASE_URL`, `MODEL_API=chat_completions`, опционально `MODEL_TLS_INSECURE=1` (корпоративный CA с некритичным Basic Constraints).

### 3. Эвалы

Операции оценки (примеры входов в `examples/`, корпус в `corpus/`):

```bash
# сборка suite из корпуса (разметка остаётся в corpus/labels, агенту не видна)
uv run python corpus/tools/build_suite.py corpus search-query cart-saved order-nocoupon > var/suite.json

uv run python -m incident_agent grade var/run.json --label examples/corpus-case.json
uv run python -m incident_agent suite var/suite.json --out var/suites/   # dryRun по умолчанию
uv run python -m incident_agent compare var/suites/left.json var/suites/right.json
uv run python -m incident_agent calibrate examples/calibration-input.json
uv run python -m incident_agent judge var/run.json --model compatible --model-id GLM
```

`suite` изолирует попытки (чистая git-копия и база на каждый повтор), пишет checkpoint после каждой попытки, останавливается по `maxAttempts`/`timeoutMs`. `compare` требует совпадения corpus/labels/grader-хэшей и полных пар (caseId, repeat); mock-прогоны в качество не входят.

Тот же код вызывается через `POST /check` — команда CLI и HTTP-адаптер используют общие функции.

Тесты и линтер:

```bash
make test   # pytest: механика workflow + грейдеры + сравнение
make lint   # ruff
```

---

<details>
<summary>Автоматические тесты Хекслета</summary>

Тесты запускаются на каждый коммит. За запуск отвечает файл `.github/workflows/hexlet-check.yml` — не удаляйте и не переименовывайте ни его, ни репозиторий.

</details>

## О Хекслете

[Хекслет](https://ru.hexlet.io/) — школа программирования: авторские программы обучения с практикой, поддержкой наставников и реальными проектами, которые остаются в резюме. Этот репозиторий — один из таких проектов.
