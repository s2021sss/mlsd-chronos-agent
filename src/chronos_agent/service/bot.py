"""Telegram-бот: тонкий клиент к API. Запуск: `python -m chronos_agent.service.bot`.

Бот сам LLM не вызывает и в календарь не пишет: он пересылает сообщения в API, показывает
план с кнопками «Подтвердить», «Изменить», «Отменить» и раз в минуту забирает из API
наступившие напоминания (раздел 1.3: фоновый цикл внутри процесса бота). Сообщения от
Telegram получает через long polling, поэтому публичный адрес боту не нужен.

Переменные окружения: `TELEGRAM_BOT_TOKEN`, `CHRONOS_API_URL`, `CHRONOS_API_TOKEN`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError
from aiogram.filters import CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from chronos_agent.service.log_setup import configure_logging

REMINDER_POLL_SECONDS = 60
# Агент в API не начинает новый шаг после 60 с, а последний вызов модели может занять ещё 60 с.
API_TIMEOUT_SECONDS = 150
# Telegram гасит индикатор «печатает…» примерно через 5 с, поэтому он обновляется чаще.
TYPING_REFRESH_SECONDS = 4
VOICE_TEXT = "Голосовые сообщения пока не понимаю, напишите текстом."
START_TEXT = (
    "Я помогаю планировать дела. Напишите, например: «завтра в 15 созвон с Петей, до пятницы "
    "сдать отчёт». Я предложу план, а в календарь запишу только после подтверждения."
)
API_ERROR_TEXT = "Сервис сейчас недоступен, попробуйте чуть позже."
ACTIONS = {"confirm": "Подтвердить", "edit": "Изменить", "cancel": "Отменить"}

log = logging.getLogger("chronos.bot")


def move_callback(plan_id: str, move: dict) -> str:
    """Данные кнопки «Перенести на …». Время передаётся в минутах Unix: ISO-строка вместе
    с id плана не помещается в 64 байта, которые Telegram разрешает для callback_data."""
    minutes = int(datetime.fromisoformat(move["start"]).timestamp()) // 60
    return f"move:{plan_id}:{move['item_index']}:{minutes}"


def plan_keyboard(plan_id: str, moves: list[dict]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"Перенести на {move['label']}", callback_data=move_callback(plan_id, move)
            )
        ]
        for move in moves
    ]
    rows.append(
        [
            InlineKeyboardButton(text=label, callback_data=f"{action}:{plan_id}")
            for action, label in ACTIONS.items()
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def connect_keyboard(url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Подключить Google Calendar", url=url)]]
    )


def reply_markup(reply: dict) -> InlineKeyboardMarkup | None:
    if reply["kind"] == "plan":
        return plan_keyboard(reply["plan_id"], reply["moves"])
    if reply["kind"] == "connect" and reply.get("url"):
        return connect_keyboard(reply["url"])
    if reply["kind"] == "status" and reply.get("plan_id"):
        return plan_keyboard(reply["plan_id"], [])
    return None


async def keep_typing(bot: Bot, chat_id: int) -> None:
    """Показывает «печатает…», пока задачу не отменят. Ошибки Telegram не мешают ответу."""
    while True:
        try:
            await bot.send_chat_action(chat_id, ChatAction.TYPING)
        except TelegramAPIError as exc:
            log.warning("индикатор набора: %s", type(exc).__name__)
        await asyncio.sleep(TYPING_REFRESH_SECONDS)


def build_dispatcher(api: httpx.AsyncClient) -> Dispatcher:
    dispatcher = Dispatcher()

    async def call_api(path: str, payload: dict | None) -> dict | None:
        try:
            response = await api.post(path, json=payload)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("API %s: %s", path, exc)
            return None
        return response.json()

    @dispatcher.message(CommandStart())
    async def start(message: Message) -> None:
        await message.answer(START_TEXT)
        reply = await call_api(f"/v1/users/{message.from_user.id}/connect", None)
        if reply is None:
            await message.answer(API_ERROR_TEXT)
            return
        await message.answer(reply["text"], reply_markup=reply_markup(reply))

    @dispatcher.message(F.voice | F.audio | F.video_note)
    async def voice(message: Message) -> None:
        await message.answer(VOICE_TEXT)

    @dispatcher.message(F.text)
    async def text(message: Message, bot: Bot) -> None:
        typing = asyncio.create_task(keep_typing(bot, message.chat.id))
        try:
            reply = await call_api(
                "/v1/messages", {"user_id": message.from_user.id, "text": message.text}
            )
        finally:
            typing.cancel()
        if reply is None:
            await message.answer(API_ERROR_TEXT)
            return
        await message.answer(reply["text"], reply_markup=reply_markup(reply))

    async def answer_decision(query: CallbackQuery, reply: dict | None) -> None:
        if reply is None:
            await query.message.answer(API_ERROR_TEXT)
            return
        await query.message.edit_reply_markup(reply_markup=None)
        await query.message.answer(reply["text"], reply_markup=reply_markup(reply))

    @dispatcher.callback_query(F.data.regexp(r"^(confirm|edit|cancel):[0-9a-f]+$"))
    async def decision(query: CallbackQuery) -> None:
        action, plan_id = query.data.split(":", 1)
        await query.answer()
        reply = await call_api(f"/v1/plans/{plan_id}/{action}", {"user_id": query.from_user.id})
        await answer_decision(query, reply)

    @dispatcher.callback_query(F.data.regexp(r"^move:[0-9a-f]+:\d+:\d+$"))
    async def move(query: CallbackQuery) -> None:
        _, plan_id, item_index, minutes = query.data.split(":")
        await query.answer()
        start = datetime.fromtimestamp(int(minutes) * 60, UTC).isoformat()
        payload = {"user_id": query.from_user.id, "item_index": int(item_index), "start": start}
        reply = await call_api(f"/v1/plans/{plan_id}/move", payload)
        await answer_decision(query, reply)

    return dispatcher


async def send_reminders(bot: Bot, reminders: list[dict]) -> int:
    """Отправляет напоминания по одному. Возвращает число отправленных.

    Ошибка одного напоминания, например пользователь заблокировал бота, не мешает остальным.
    """
    sent = 0
    for reminder in reminders:
        try:
            await bot.send_message(reminder["user_id"], reminder["text"])
        except TelegramAPIError as exc:
            log.warning("напоминание %s: %s", reminder.get("reminder_id"), type(exc).__name__)
            continue
        sent += 1
    return sent


async def reminder_loop(bot: Bot, api: httpx.AsyncClient) -> None:
    """Раз в минуту забирает наступившие напоминания. Цикл не завершается из-за ошибки:
    иначе напоминания перестали бы приходить, а контейнер бота продолжал бы работать."""
    while True:
        try:
            response = await api.post("/v1/reminders/claim")
            response.raise_for_status()
            await send_reminders(bot, response.json())
        except (httpx.HTTPError, OSError) as exc:
            log.warning("напоминания: %s", exc)
        except Exception:
            log.exception("напоминания: непредвиденная ошибка, цикл продолжается")
        await asyncio.sleep(REMINDER_POLL_SECONDS)


async def main() -> None:
    configure_logging()
    bot = Bot(os.environ["TELEGRAM_BOT_TOKEN"])
    try:
        await bot.delete_webhook(drop_pending_updates=False)
    except TelegramNetworkError as exc:
        log.warning("не удалось снять webhook: %s", type(exc).__name__)
    async with httpx.AsyncClient(
        base_url=os.environ["CHRONOS_API_URL"],
        headers={"X-Api-Token": os.environ["CHRONOS_API_TOKEN"]},
        timeout=API_TIMEOUT_SECONDS,
    ) as api:
        reminders = asyncio.create_task(reminder_loop(bot, api))
        try:
            await build_dispatcher(api).start_polling(bot)
        finally:
            reminders.cancel()


if __name__ == "__main__":
    asyncio.run(main())
