"""Исполнитель подтверждённого плана без LLM (раздел 2.2, «Этап 4»).

Элементы выполняются по одному, результат каждого записывается в `executed_items`. При
повторном запуске выполненные элементы пропускаются, а событие создаётся с id из
`event_id_for`, поэтому сбой посередине плана и повторное нажатие не плодят дубликаты.
Напоминания о встречах хранятся в SQLite и приходят в Telegram (раздел 1.4).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from chronos_agent.service.calendar_backend import CalendarApiError, CalendarBackend
from chronos_agent.service.google_api import REMINDER_EVENT_MINUTES, event_id_for
from chronos_agent.service.storage import PlanRecord, Storage

DONE, FAILED = "done", "failed"


@dataclass(frozen=True)
class ItemResult:
    item_index: int
    status: str
    error: str | None


def execute_plan(plan: PlanRecord, calendar: CalendarBackend, storage: Storage) -> list[ItemResult]:
    """Выполняет все элементы плана и возвращает итог по каждому.

    Ошибка одного элемента не останавливает остальные: пользователь увидит, что именно
    не записалось. `GoogleAuthExpired` пробрасывается наверх, потому что без доступа не
    выполнится ни один элемент.
    """
    snapshot = {entry["id"]: entry for entry in plan.calendar_snapshot}
    results = []
    for index, item in enumerate(plan.items):
        if storage.item_status(plan.plan_id, index) == DONE:
            results.append(ItemResult(index, DONE, None))
            continue
        try:
            external_id = _apply(plan, index, item, snapshot, calendar, storage)
        except CalendarApiError as exc:
            storage.record_item(plan.plan_id, index, FAILED, None, str(exc))
            results.append(ItemResult(index, FAILED, str(exc)))
            continue
        storage.record_item(plan.plan_id, index, DONE, external_id, None)
        results.append(ItemResult(index, DONE, None))
    return results


def _apply(
    plan: PlanRecord,
    index: int,
    item: dict,
    snapshot: dict[str, dict],
    calendar: CalendarBackend,
    storage: Storage,
) -> str | None:
    op, kind, title = item["op"], item["type"], item["title"]
    if op == "create":
        if kind == "task":
            return calendar.create_task(title, date.fromisoformat(item["start"][:10]))
        start = datetime.fromisoformat(item["start"])
        if kind == "reminder":
            end = start + timedelta(minutes=REMINDER_EVENT_MINUTES)
        else:
            end = datetime.fromisoformat(item["end"])
        event_id = calendar.create_event(event_id_for(plan.plan_id, index), title, start, end, kind)
        if kind == "reminder":
            storage.add_reminder(plan.user_id, event_id, f"Напоминание: {title}", start)
        elif item.get("remind"):
            storage.add_reminder(
                plan.user_id,
                event_id,
                f"Скоро встреча: {title}",
                datetime.fromisoformat(item["remind"]),
            )
        return event_id

    target = item["target"]
    entry = snapshot[target]
    if entry["type"] == "task":
        if op == "update":
            calendar.move_task(target, date.fromisoformat(item["start"][:10]))
        elif op == "delete":
            calendar.delete_task(target)
        else:
            calendar.complete_task(target)
        return target

    if op == "delete":
        calendar.delete_event(target)
        storage.drop_event_reminders(plan.user_id, target)
        return target
    if op != "update":
        raise CalendarApiError(f"операция {op} не применяется к событию", status=None)
    start = datetime.fromisoformat(item["start"])
    if item.get("end"):
        end = datetime.fromisoformat(item["end"])
    else:
        end = start + timedelta(minutes=REMINDER_EVENT_MINUTES)
    calendar.move_event(target, start, end)
    shift = start - datetime.fromisoformat(entry["start"])
    for reminder in storage.event_reminders(plan.user_id, target):
        storage.move_reminder(
            reminder["reminder_id"], datetime.fromisoformat(reminder["remind_at"]) + shift
        )
    return target
