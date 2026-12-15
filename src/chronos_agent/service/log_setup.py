"""Настройка логов API и бота без секретов и идентификаторов пользователей.

httpx пишет в лог полный URL запроса, а в URL Bot API стоит токен бота
(`/bot<токен>/sendMessage`), uvicorn пишет путь `/v1/users/<id Telegram>/connect`.
Фильтр заменяет оба значения до того, как строка попадёт в лог.
"""

from __future__ import annotations

import logging
import re

LOG_FORMAT = "%(asctime)s %(name)s %(message)s"
BOT_TOKEN_PATTERN = re.compile(r"/bot\d+:[A-Za-z0-9_-]+")
USER_PATH_PATTERN = re.compile(r"/users/\d+")
OWN_HANDLER_LOGGERS = ("uvicorn.access", "uvicorn.error")


def redact(text: str) -> str:
    """Возвращает строку лога без токена бота и id пользователя в путях API."""
    text = BOT_TOKEN_PATTERN.sub("/bot***", text)
    return USER_PATH_PATTERN.sub("/users/***", text)


class RedactingFilter(logging.Filter):
    """Подменяет сообщение записи на версию без секретов. Запись никогда не отбрасывает."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        cleaned = redact(message)
        if cleaned != message:
            record.msg, record.args = cleaned, None
        return True


def configure_logging() -> None:
    """Включает логи уровня INFO и фильтр секретов для корневого логгера и логгеров uvicorn."""
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    redacting_filter = RedactingFilter()
    for handler in logging.getLogger().handlers:
        handler.addFilter(redacting_filter)
    for name in OWN_HANDLER_LOGGERS:
        logging.getLogger(name).addFilter(redacting_filter)
