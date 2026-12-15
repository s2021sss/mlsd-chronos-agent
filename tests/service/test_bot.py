"""Клавиатура плана в Telegram."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage

from chronos_agent.service.bot import plan_keyboard, send_reminders

PLAN_ID = "bdb615f864e0417da535852b1c95e283"
TELEGRAM_CALLBACK_LIMIT_BYTES = 64
BLOCKED_USER, ACTIVE_USER = 1, 2


def test_move_buttons_fit_telegram_limit_and_keep_time() -> None:
    move = {"item_index": 12, "start": "2026-12-11T14:00:00+03:00", "label": "14:00"}

    keyboard = plan_keyboard(PLAN_ID, [move])

    button = keyboard.inline_keyboard[0][0]
    _, plan_id, item_index, minutes = button.callback_data.split(":")
    assert button.text == "Перенести на 14:00"
    assert len(button.callback_data.encode()) <= TELEGRAM_CALLBACK_LIMIT_BYTES
    assert (plan_id, item_index) == (PLAN_ID, "12")
    restored = datetime.fromtimestamp(int(minutes) * 60, UTC)
    assert restored == datetime.fromisoformat(move["start"])
    assert [button.text for button in keyboard.inline_keyboard[1]] == [
        "Подтвердить",
        "Изменить",
        "Отменить",
    ]


def test_blocked_user_does_not_stop_other_reminders() -> None:
    class BlockingBot:
        def __init__(self) -> None:
            self.delivered: list[int] = []

        async def send_message(self, chat_id: int, text: str) -> None:
            if chat_id == BLOCKED_USER:
                raise TelegramForbiddenError(SendMessage(chat_id=chat_id, text=text), "blocked")
            self.delivered.append(chat_id)

    bot = BlockingBot()
    reminders = [
        {"reminder_id": 1, "user_id": BLOCKED_USER, "text": "скоро"},
        {"reminder_id": 2, "user_id": ACTIVE_USER, "text": "скоро"},
    ]

    sent = asyncio.run(send_reminders(bot, reminders))

    assert sent == 1
    assert bot.delivered == [ACTIVE_USER]
