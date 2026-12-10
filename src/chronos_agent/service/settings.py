"""Настройки сервиса из переменных окружения. Пример лежит в `.env.example`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

CALENDAR_BACKENDS = ("google", "memory")
LLM_BACKENDS = ("api", "stub")
DEFAULT_MODEL = "deepseek-v4-1-flash-economy-261017"
DEFAULT_REDIRECT_URI = "http://localhost:8000/oauth/callback"
DEFAULT_DATABASE = "data/service/chronos.sqlite3"
DEFAULT_LLM_TIMEOUT_SECONDS = 30  # раздел 3.3: таймаут вызова модели
DEFAULT_MEMORY_TIMEZONE = "Europe/Moscow"


class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    """Настройки API.

    `calendar_backend`: `google` для работы с аккаунтом пользователя, `memory` для нагрузочного
    теста и демонстрации без Google. `llm_backend`: `api` вызывает модель, `stub` отвечает
    заглушкой с задержкой из прогонов HW3 и нужен только для нагрузочного теста.
    """

    api_token: str
    database_path: Path
    calendar_backend: str
    llm_backend: str
    model: str
    thinking: bool
    llm_timeout_seconds: float
    memory_timezone: str
    google_client_secret_file: Path | None
    google_redirect_uri: str
    token_key: str | None
    telegram_bot_token: str | None

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Settings:
        def required(name: str) -> str:
            value = environ.get(name, "").strip()
            if not value:
                raise SettingsError(f"не задана переменная окружения {name}")
            return value

        calendar_backend = environ.get("CHRONOS_CALENDAR", "google")
        llm_backend = environ.get("CHRONOS_LLM", "api")
        if calendar_backend not in CALENDAR_BACKENDS:
            raise SettingsError(f"CHRONOS_CALENDAR должен быть одним из {CALENDAR_BACKENDS}")
        if llm_backend not in LLM_BACKENDS:
            raise SettingsError(f"CHRONOS_LLM должен быть одним из {LLM_BACKENDS}")
        secret_file = environ.get("GOOGLE_CLIENT_SECRET_FILE")
        settings = cls(
            api_token=required("CHRONOS_API_TOKEN"),
            database_path=Path(environ.get("CHRONOS_DATABASE", DEFAULT_DATABASE)),
            calendar_backend=calendar_backend,
            llm_backend=llm_backend,
            model=environ.get("CHRONOS_MODEL", DEFAULT_MODEL),
            thinking=environ.get("CHRONOS_THINKING", "1") == "1",
            llm_timeout_seconds=float(
                environ.get("CHRONOS_LLM_TIMEOUT", DEFAULT_LLM_TIMEOUT_SECONDS)
            ),
            memory_timezone=environ.get("CHRONOS_MEMORY_TIMEZONE", DEFAULT_MEMORY_TIMEZONE),
            google_client_secret_file=Path(secret_file) if secret_file else None,
            google_redirect_uri=environ.get("GOOGLE_REDIRECT_URI", DEFAULT_REDIRECT_URI),
            token_key=environ.get("CHRONOS_TOKEN_KEY") or None,
            telegram_bot_token=environ.get("TELEGRAM_BOT_TOKEN") or None,
        )
        if settings.calendar_backend == "google":
            if settings.google_client_secret_file is None:
                raise SettingsError("для CHRONOS_CALENDAR=google нужен GOOGLE_CLIENT_SECRET_FILE")
            if settings.token_key is None:
                raise SettingsError("для CHRONOS_CALENDAR=google нужен CHRONOS_TOKEN_KEY")
        if settings.llm_backend == "api":
            required("LLM_BASE_URL")
            required("LLM_API_KEY")
        return settings
