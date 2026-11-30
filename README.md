# Chronos Agent

Автономный помощник для планирования времени. Пользователь общается с ботом в Telegram
обычным текстом или голосом («перенеси созвон на завтра после обеда», «напомни про отчёт
за час»), а агент разбирает сообщение, ищет свободные окна и предлагает план изменений в
Google Calendar и Google Tasks. Изменения применяются только после подтверждения кнопкой;
напоминания бот присылает в Telegram.

**Цель:** упростить планирование повседневных дел, сократить время на организацию задач и
помочь эффективнее распределять время.

## Возможности (план)

- Диалог через Telegram-бот на естественном языке: текст и голосовые сообщения
- Разбор списка дел из одного сообщения на встречи, задачи и напоминания
- Управление Google Calendar: создание, перенос, отмена событий, поиск свободных слотов
- Задачи без конкретного времени - в Google Tasks
- Учёт часового пояса пользователя
- Напоминания и предложения по переносу при конфликтах в расписании
- Подтверждение пользователем перед любым изменением календаря; уточняющие вопросы, если данных не хватает

Подробности - в [дизайн-документе](docs/ml_system_design_doc.md).

## Стек (план)

Python 3.11+, aiogram 3, FastAPI, PostgreSQL, Docker Compose; LLM с tool calling
через OpenAI-совместимый API (сравнивались Deepseek, GLM и Seed); ASR - Whisper (`faster-whisper`);
Google Calendar API и Google Tasks API.

## Структура

```text
docs/                         # дизайн-документ
data/                         # наборы для оценки, источники в data/README.md
notebooks/                    # EDA
reports/                      # выводы EDA (eda.md), сравнение моделей (models.md), прогоны в runs/
scripts/                      # подготовка данных, оценка (evaluate.py), сравнение (compare.py)
src/chronos_agent/
  common/                     # данные, метрики, схема плана, клиент LLM, общие правила промпта
  rules_baseline/             # итерация 1: бейзлайн на правилах
  single_call/                # итерация 2: один вызов LLM без календаря
  agent/                      # итерация 3: агент с инструментами чтения календаря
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
