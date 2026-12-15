"""Ядро сервиса: сообщение пользователя превращается в план, план выполняется после подтверждения.

Поток одного сообщения (раздел 2.2):
1. снимок календаря пользователя в формате имитации календаря офлайн-оценки («Этап 2»);
2. агент из `chronos_agent.agent.loop` с инструментами чтения этого снимка;
3. план, вопрос или ответ сохраняются в SQLite вместе со снимком;
4. после «Подтвердить» план выполняет `executor.execute_plan` без LLM.

Если бот задал уточняющий вопрос или пользователь нажал «Изменить», следующее сообщение
склеивается с исходным: так агент видит весь контекст, а `span` остаётся фрагментом текста.
Склеиваются не больше двух сообщений: если и после ответа на вопрос данных не хватает, новым
контекстом становится только последнее сообщение. Иначе несвязанные фразы копились бы в одну
растущую склейку (это нашёл нагрузочный тест с настоящей моделью, раздел 4.4).

Перенос и отмену встреч, где пользователь не организатор, бот из плана убирает и объясняет
почему (раздел 1.3). Ответ модели в `prediction` при этом не меняется, исполнитель получает
оставшиеся элементы через `approved_items`.
"""

from __future__ import annotations

import secrets
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

import httpx
import openai

from chronos_agent.agent.loop import AgentDeadlineExceeded
from chronos_agent.service import privacy, slots, texts
from chronos_agent.service.calendar_backend import (
    CalendarApiError,
    CalendarBackend,
    InMemoryCalendar,
)
from chronos_agent.service.executor import DONE, execute_plan
from chronos_agent.service.google_api import (
    GoogleAuthExpired,
    GoogleCalendar,
    OAuthClient,
    authorization_url,
    exchange_code,
    refresh_access_token,
)
from chronos_agent.service.storage import GoogleTokens, PlanRecord, Storage

ACCESS_TOKEN_MARGIN_SECONDS = 60
EDIT_MARKER = "Исправление:"
CONNECT_TEXT = "Подключите Google Calendar по ссылке, затем вернитесь сюда:"
MODEL_ERROR_TEXT = "Модель сейчас не ответила. Попробуйте отправить сообщение ещё раз."
CALENDAR_ERROR_TEXT = "Google Calendar сейчас недоступен. Попробуйте чуть позже."
DAILY_MESSAGE_LIMIT = 100
LIMIT_TEXT = "На сегодня лимит сообщений исчерпан, продолжим завтра."
PLAN_NOT_FOUND_TEXT = "План не найден."
PLAN_DECIDED_TEXT = "Этот план уже обработан."
SLOT_GONE_TEXT = "Этот вариант уже недоступен. Нажмите «Изменить» и напишите удобное время."


class NotConnected(RuntimeError):
    """У пользователя нет действующего доступа к Google."""


@dataclass(frozen=True)
class BotReply:
    """Ответ бота на сообщение или кнопку.

    `kind`: `plan`, `clarify`, `answer`, `unsupported`, `connect`, `error`, `limit` или `status`.
    Для `plan` заполнен `plan_id`, для `connect` ссылка `url`. `moves` это кнопки
    «Перенести на …»: `{"item_index": int, "start": ISO-время, "label": подпись}`.
    """

    kind: str
    text: str
    plan_id: str | None = None
    url: str | None = None
    items: list[dict] = field(default_factory=list)
    moves: list[dict] = field(default_factory=list)


class CalendarProvider(Protocol):
    def for_user(self, user_id: int) -> CalendarBackend: ...

    def connect_url(self, user_id: int) -> str | None: ...


class PlanningAgent(Protocol):
    def __call__(self, example: dict) -> dict: ...


class MemoryCalendars:
    """Календари в памяти процесса: по одному на пользователя, подключение не нужно."""

    def __init__(self, timezone: str) -> None:
        self.timezone = timezone
        self.calendars: dict[int, InMemoryCalendar] = {}

    def for_user(self, user_id: int) -> CalendarBackend:
        return self.calendars.setdefault(user_id, InMemoryCalendar(self.timezone))

    def connect_url(self, user_id: int) -> str | None:
        return None


class GoogleCalendars:
    """Календари Google: обновляет access-токен и выдаёт клиент календаря пользователя."""

    def __init__(self, storage: Storage, client: OAuthClient, http: httpx.Client) -> None:
        self.storage = storage
        self.client = client
        self.http = http

    def connect_url(self, user_id: int) -> str | None:
        state = secrets.token_urlsafe(24)
        self.storage.ensure_user(user_id)
        self.storage.save_oauth_state(state, user_id)
        return authorization_url(self.client, state)

    def finish_connect(self, state: str, code: str) -> int:
        """Обмен кода из redirect на токены. Возвращает id пользователя Telegram."""
        user_id = self.storage.pop_oauth_state(state)
        if user_id is None:
            raise NotConnected("ссылка для входа устарела, запросите новую командой /start")
        grant = exchange_code(self.http, self.client, code)
        timezone = GoogleCalendar.fetch_timezone(self.http, grant.access_token)
        self.storage.save_tokens(
            user_id, GoogleTokens(grant.refresh_token, grant.access_token, grant.expires_at)
        )
        self.storage.set_timezone(user_id, timezone)
        return user_id

    def for_user(self, user_id: int) -> CalendarBackend:
        tokens = self.storage.tokens(user_id)
        timezone = self.storage.user_timezone(user_id)
        if tokens is None or timezone is None:
            raise NotConnected("Google Calendar не подключён")
        access_token = tokens.access_token
        expires_at = tokens.access_expires_at or 0
        if access_token is None or expires_at - ACCESS_TOKEN_MARGIN_SECONDS < time.time():
            try:
                grant = refresh_access_token(self.http, self.client, tokens.refresh_token)
            except GoogleAuthExpired as exc:
                self.storage.forget_tokens(user_id)
                raise NotConnected("доступ к Google истёк") from exc
            access_token = grant.access_token
            self.storage.save_tokens(
                user_id,
                GoogleTokens(
                    grant.refresh_token or tokens.refresh_token, access_token, grant.expires_at
                ),
            )
        return GoogleCalendar(self.http, access_token, timezone)


class ChronosService:
    def __init__(
        self,
        storage: Storage,
        calendars: CalendarProvider,
        agent: PlanningAgent,
        clock: Callable[[], datetime],
    ) -> None:
        self.storage = storage
        self.calendars = calendars
        self.agent = agent
        self.clock = clock

    def _connect_reply(self, user_id: int) -> BotReply:
        url = self.calendars.connect_url(user_id)
        return BotReply("connect", CONNECT_TEXT, url=url)

    def handle_message(self, user_id: int, text: str) -> BotReply:
        now = self.clock()
        if self.storage.messages_since(user_id, now - timedelta(days=1)) >= DAILY_MESSAGE_LIMIT:
            return BotReply("limit", LIMIT_TEXT)
        try:
            calendar = self.calendars.for_user(user_id)
            timezone = calendar.timezone()
            snapshot = calendar.snapshot(now)
        except NotConnected:
            return self._connect_reply(user_id)
        except GoogleAuthExpired:
            self.storage.forget_tokens(user_id)
            return self._connect_reply(user_id)
        except CalendarApiError:
            return BotReply("error", CALENDAR_ERROR_TEXT)

        text = privacy.mask_contacts(text)
        context, previous_plan_id = self.storage.pop_pending_context(user_id)
        self.storage.close_pending_plans(user_id)
        full_text = f"{context}\n{text}" if context else text
        local_now = now.astimezone(ZoneInfo(timezone)).replace(microsecond=0)
        plan_id = uuid.uuid4().hex
        example = {
            "id": plan_id,
            "text": full_text,
            "now": local_now.isoformat(),
            "timezone": timezone,
            "calendar": snapshot,
        }
        started = time.perf_counter()
        try:
            prediction = self.agent(example)
        except (openai.APIError, httpx.HTTPError, AgentDeadlineExceeded):
            if context:
                self.storage.set_pending_context(user_id, context)
            if previous_plan_id:
                self.storage.set_pending_edit(user_id, previous_plan_id)
            return BotReply("error", MODEL_ERROR_TEXT)
        latency = time.perf_counter() - started
        trace = prediction.pop("trace", {})
        outcome = prediction["outcome"]
        asks_series = texts.SERIES_CHANGE in prediction["missing"]
        if outcome == "clarify" and not asks_series:
            self.storage.set_pending_context(user_id, text if context else full_text)
            if previous_plan_id:
                self.storage.set_pending_edit(user_id, previous_plan_id)
        notes, approved_items = [], None
        if outcome == "plan":
            approved_items, foreign_titles = _without_foreign_changes(prediction["items"], snapshot)
            if foreign_titles:
                notes.append(texts.foreign_note(foreign_titles))
            unparsed = texts.unparsed_note(trace.get("unparsed", []))
            if unparsed:
                notes.append(unparsed)
        items = approved_items if approved_items is not None else prediction["items"]
        has_actions = outcome == "plan" and bool(items)
        record = PlanRecord(
            plan_id=plan_id,
            user_id=user_id,
            text=full_text,
            timezone=timezone,
            received_at=now.astimezone(UTC).isoformat(timespec="seconds"),
            calendar_snapshot=snapshot,
            prediction=prediction,
            outcome=outcome,
            status="pending" if has_actions else "closed",
            approved_items=approved_items,
            previous_plan_id=previous_plan_id,
        )
        self.storage.save_plan(record, latency, trace)
        if has_actions:
            free_options = slots.alternatives(items, snapshot, now, timezone)
            reply_text = texts.plan_text(items, snapshot, timezone, free_options, notes)
            moves = _move_buttons(items, free_options, timezone)
            return BotReply("plan", reply_text, plan_id=plan_id, items=items, moves=moves)
        if outcome == "plan":
            return BotReply("status", "\n".join(notes))
        if outcome == "clarify":
            return BotReply("clarify", texts.clarify_text(prediction["missing"]))
        if outcome == "answer":
            window = prediction.get("answer_window")
            return BotReply("answer", texts.answer_text(window, snapshot, now, timezone))
        return BotReply("unsupported", texts.UNSUPPORTED_TEXT)

    def _own_plan(self, user_id: int, plan_id: str) -> PlanRecord | None:
        plan = self.storage.plan(plan_id)
        if plan is None or plan.user_id != user_id or plan.outcome != "plan":
            return None
        return plan

    def confirm(self, user_id: int, plan_id: str) -> BotReply:
        plan = self._own_plan(user_id, plan_id)
        if plan is None:
            return BotReply("status", PLAN_NOT_FOUND_TEXT)
        if not self.storage.switch_plan_status(plan_id, ("pending", "failed"), "executing"):
            return BotReply("status", PLAN_DECIDED_TEXT)
        try:
            calendar = self.calendars.for_user(user_id)
            results = execute_plan(plan, calendar, self.storage, self.clock())
        except NotConnected:
            self.storage.switch_plan_status(plan_id, ("executing",), "pending")
            return self._connect_reply(user_id)
        except GoogleAuthExpired:
            self.storage.forget_tokens(user_id)
            self.storage.switch_plan_status(plan_id, ("executing",), "pending")
            return self._connect_reply(user_id)
        failed_indexes = {result.item_index for result in results if result.status != DONE}
        self.storage.switch_plan_status(
            plan_id, ("executing",), "failed" if failed_indexes else "done"
        )
        reply_text = texts.confirm_text(plan.items, failed_indexes, plan.timezone)
        if not failed_indexes:
            return BotReply("status", reply_text)
        return BotReply("status", reply_text, plan_id=plan_id)

    def cancel(self, user_id: int, plan_id: str) -> BotReply:
        if self._own_plan(user_id, plan_id) is None:
            return BotReply("status", PLAN_NOT_FOUND_TEXT)
        if not self.storage.switch_plan_status(plan_id, ("pending",), "cancelled"):
            return BotReply("status", PLAN_DECIDED_TEXT)
        return BotReply("status", "Отменил, в календаре ничего не изменилось.")

    def edit(self, user_id: int, plan_id: str) -> BotReply:
        plan = self._own_plan(user_id, plan_id)
        if plan is None:
            return BotReply("status", PLAN_NOT_FOUND_TEXT)
        if not self.storage.switch_plan_status(plan_id, ("pending",), "edited"):
            return BotReply("status", PLAN_DECIDED_TEXT)
        self.storage.set_pending_context(user_id, f"{plan.text}\n{EDIT_MARKER}")
        self.storage.set_pending_edit(user_id, plan_id)
        return BotReply("status", "Напишите, что поправить, например «не в 15, а в 16».")

    def move(self, user_id: int, plan_id: str, item_index: int, start: str) -> BotReply:
        """Переносит встречу плана на предложенное свободное время и сразу выполняет план.

        Время принимается, только если оно есть среди вариантов, пересчитанных по снимку
        календаря этого плана: так кнопку нельзя подделать и нельзя нажать устаревший вариант.
        """
        plan = self._own_plan(user_id, plan_id)
        if plan is None:
            return BotReply("status", PLAN_NOT_FOUND_TEXT)
        if plan.status != "pending":
            return BotReply("status", PLAN_DECIDED_TEXT)
        try:
            new_start = datetime.fromisoformat(start)
        except ValueError:
            return BotReply("status", SLOT_GONE_TEXT, plan_id=plan_id)
        options = slots.alternatives(
            plan.items, plan.calendar_snapshot, self.clock(), plan.timezone
        ).get(item_index, [])
        if new_start.tzinfo is None or new_start not in options:
            return BotReply("status", SLOT_GONE_TEXT, plan_id=plan_id)
        moved = slots.shifted_items(plan.items, item_index, new_start, plan.timezone)
        if not self.storage.approve_items(plan_id, moved):
            return BotReply("status", PLAN_DECIDED_TEXT)
        return self.confirm(user_id, plan_id)

    def claim_due_reminders(self) -> list[dict]:
        return self.storage.claim_due_reminders(self.clock())


def _without_foreign_changes(
    items: list[dict], snapshot: list[dict]
) -> tuple[list[dict] | None, list[str]]:
    """Убирает перенос и отмену встреч, у которых пользователь не организатор.

    Returns:
        Пару `(элементы для исполнителя, названия убранных встреч)`. Если убирать нечего,
        первый элемент None: исполнитель возьмёт ответ модели как есть.
    """
    by_id = {entry["id"]: entry for entry in snapshot}
    kept, foreign_titles = [], []
    for item in items:
        target = by_id.get(item.get("target") or "")
        if target and target.get("foreign") and item["op"] in ("update", "delete"):
            foreign_titles.append(target["title"])
        else:
            kept.append(item)
    if not foreign_titles:
        return None, []
    return kept, foreign_titles


def _move_buttons(
    items: list[dict], free_options: dict[int, list[datetime]], timezone: str
) -> list[dict]:
    """Кнопки «Перенести на …» для единственной встречи плана, которая пересекается с календарём.

    Если пересечений несколько, кнопки не показываются: подписи «14:00» без названия встречи
    были бы неоднозначны, и пользователь поправляет план через «Изменить».
    """
    if len(free_options) != 1:
        return []
    zone = ZoneInfo(timezone)
    [(index, starts)] = free_options.items()
    meeting_day = slots.moment(items[index]["start"], zone).date()
    return [
        {
            "item_index": index,
            "start": start.isoformat(),
            "label": texts.slot_label(start, meeting_day),
        }
        for start in starts
    ]
