"""Фильтр логов убирает токен бота и id пользователя."""

from __future__ import annotations

import logging

from chronos_agent.service.log_setup import RedactingFilter, redact


def test_redact_bot_token_and_user_id() -> None:
    line = (
        "HTTP Request: POST https://api.telegram.org/bot8687446189:AAH-secret_Token/sendMessage; "
        "POST http://api:8000/v1/users/120515872/connect"
    )

    cleaned = redact(line)

    assert "secret" not in cleaned
    assert "120515872" not in cleaned
    assert "/bot***/sendMessage" in cleaned
    assert "/v1/users/***/connect" in cleaned


def test_filter_rewrites_formatted_record() -> None:
    record = logging.LogRecord(
        "httpx", logging.INFO, __file__, 1, "HTTP Request: %s %s", ("POST", "/bot1:abc/x"), None
    )

    assert RedactingFilter().filter(record) is True
    assert record.getMessage() == "HTTP Request: POST /bot***/x"
