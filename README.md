# Chronos Agent

Помощник для планирования времени в Telegram. Пользователь пишет боту обычным текстом
(«перенеси созвон на завтра после обеда», «напомни про отчёт за час»), агент разбирает
сообщение, смотрит календарь и предлагает план изменений в Google Calendar и Google Tasks.
В календарь записывается только то, что пользователь подтвердил кнопкой, а напоминания бот
присылает в Telegram.

**Цель:** упростить планирование повседневных дел, сократить время на организацию задач и
помочь эффективнее распределять время.

## Возможности

- Разбор списка дел из одного сообщения на встречи, задачи и напоминания
- Создание, перенос и отмена событий в Google Calendar, задачи без времени в Google Tasks
- Предупреждение о пересечении с календарём и кнопки переноса на ближайшее свободное время
- Ответы на вопросы о расписании («что у меня завтра»)
- Учёт часового пояса пользователя
- Подтверждение перед любым изменением календаря и уточняющий вопрос, если данных не хватает
- Напоминания о встречах в Telegram
- Голосовые сообщения (Whisper) запланированы на следующую итерацию, пока бот просит написать текстом

Подробности в [дизайн-документе](docs/ml_system_design_doc.md).

## Стек

Python 3.11+, aiogram 3, FastAPI, SQLite, Docker Compose. LLM с tool calling через
OpenAI-совместимый API (сравнивались Deepseek, GLM и Seed), Google Calendar API и Google
Tasks API. Распознавание речи на Whisper (`faster-whisper`) появится в следующей итерации.

## Структура

```text
docs/                         # дизайн-документ, инструкция по подключению Google
data/                         # наборы для оценки, источники в data/README.md
notebooks/                    # EDA
reports/                      # EDA, сравнение моделей, нагрузочный тест (load_test.md)
scripts/                      # подготовка данных, оценка (evaluate.py), сравнение (compare.py)
src/chronos_agent/
  common/                     # данные, метрики, схема плана, клиент LLM, общие правила промпта
  rules_baseline/             # итерация 1: бейзлайн на правилах
  single_call/                # итерация 2: один вызов LLM без календаря
  agent/                      # итерация 3: агент с инструментами чтения календаря
  service/                    # инференс: API, Telegram-бот, Google, исполнитель плана
scripts/load/                 # нагрузочный тест (locust) и отчёт по нему
tests/                        # тесты, разложены по тем же папкам
pyproject.toml                # зависимости и настройки ruff
uv.lock                       # зафиксированные версии зависимостей
.pre-commit-config.yaml       # pre-commit хуки
.github/workflows/checks.yml  # CI: pre-commit и pytest на каждый push и PR
```

## Разработка

Нужны [uv](https://docs.astral.sh/uv/) и Python ≥ 3.11.

```bash
uv sync                          # окружение и dev-зависимости
uv run pre-commit install        # хуки на каждый коммит
uv run pre-commit run --all-files
uv run ruff check . && uv run ruff format --check .
uv run pytest
```

Данные для оценки (подробнее в [data/README.md](data/README.md)):

```bash
uv run python scripts/download_massive.py       # MASSIVE, русская часть
uv run python scripts/generate_synthetic.py     # синтетика, нужны LLM_* из .env.example
uv run python scripts/build_datasets.py         # сборка, проверка, dev и test
```

EDA: [notebooks/01_eda.ipynb](notebooks/01_eda.ipynb), выводы в [reports/eda.md](reports/eda.md).

## Бейзлайны и основная модель

Три конфигурации из «Этапа 2» дизайн-документа, результаты и выводы в [reports/models.md](reports/models.md), полные таблицы в [reports/model_tables.md](reports/model_tables.md).

```bash
uv run python scripts/evaluate.py rules --split test --scope single
uv run python scripts/evaluate.py single_call --model glm-5-3-flash-260828 --split test --scope no_calendar
uv run python scripts/evaluate.py agent --model deepseek-v4-1-flash-economy-261017 --thinking --split test
uv run python scripts/compare.py            # таблицы по сохранённым предсказаниям, без API
```

Для LLM нужны `LLM_BASE_URL` и `LLM_API_KEY` в `.env`. Ответы кэшируются в `data/llm_cache/`, с `CHRONOS_OFFLINE=1` прогоны идут только из кэша.

## Запуск сервиса

Архитектура и инфраструктура описаны в разделе 4 [дизайн-документа](docs/ml_system_design_doc.md#4-внедрение), нагрузочный тест в [reports/load_test.md](reports/load_test.md).

**Один раз.** Создать бота в @BotFather, проект и OAuth-клиент в Google Cloud и сгенерировать ключи сервиса. Пошаговая инструкция со ссылками, настройками экрана согласия и разбором частых ошибок лежит в [docs/google_setup.md](docs/google_setup.md). В итоге в корне репозитория должны лежать два файла, которые не попадают ни в git, ни в образ Docker:

| Файл | Что в нём |
|---|---|
| `.env` | `LLM_BASE_URL`, `LLM_API_KEY`, `TELEGRAM_BOT_TOKEN`, `CHRONOS_API_TOKEN`, `CHRONOS_TOKEN_KEY` |
| `client_secret.json` | OAuth-клиент Google типа Web application с redirect URI `http://localhost:8000/oauth/callback` |

**Запуск:**

```bash
docker compose up --build
```

Дальше написать боту `/start`, нажать «Подключить Google Calendar», разрешить доступ и отправить, например, «завтра в 15 созвон с Петей». Бот покажет план, а после «Подтвердить» событие появится в календаре.

Без Google и Telegram API можно проверить так:

```bash
CHRONOS_API_TOKEN=dev CHRONOS_CALENDAR=memory uv run uvicorn chronos_agent.service.api:app
curl -s localhost:8000/v1/messages -H 'X-Api-Token: dev' -H 'Content-Type: application/json' \
    -d '{"user_id": 1, "text": "завтра в 15 созвон с Петей"}'
```

Так календарь хранится в памяти, а агент вызывает модель, поэтому нужен `LLM_API_KEY` в `.env`. Если ключа модели нет, вместо первой команды можно запустить сервис с заглушкой: она не вызывает модель, превращает текст сообщения в одну задачу на завтра и отвечает с задержкой настоящего агента, около 5 секунд, но вся остальная цепочка (ручки, снимок календаря, план, подтверждение) работает тем же кодом.

```bash
CHRONOS_API_TOKEN=dev CHRONOS_CALENDAR=memory CHRONOS_LLM=stub uv run uvicorn chronos_agent.service.api:app
```

**Метрики пилота.** Онлайн-метрики раздела 2.1 дизайн-документа считаются по таблице `plans`: число сообщений по исходам, acceptance, edit и cancel rate по элементам плана, задержка p95 и расход токенов за последние дни.

```bash
docker compose exec api python scripts/pilot_summary.py --database /data/chronos.sqlite3 --days 1
```
