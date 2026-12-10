"""Клавиатура плана в Telegram."""

from __future__ import annotations

from datetime import UTC, datetime

from chronos_agent.service.bot import plan_keyboard

PLAN_ID = "bdb615f864e0417da535852b1c95e283"
TELEGRAM_CALLBACK_LIMIT_BYTES = 64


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
