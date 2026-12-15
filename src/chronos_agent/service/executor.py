"""Исполнитель подтверждённого плана без LLM (раздел 2.2, «Этап 4»).

Элементы выполняются по одному, результат каждого записывается в `executed_items`. При
повторном запуске выполненные элементы пропускаются, а событие создаётся с id из
`event_id_for`, поэтому сбой посередине плана и повторное нажатие не плодят дубликаты.
Напоминания хранятся в SQLite и приходят в Telegram (раздел 1.4). О встрече бот напоминает
за столько минут, сколько попросил пользователь, а если он не сказал, за 15 минут. О задаче
напоминает в 9:00 в день срока. Подставленное время, которое уже прошло, не ставится.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from chronos_agent.service.calendar_backend import CalendarApiError, CalendarBackend
from chronos_agent.service.google_api import REMINDER_EVENT_MINUTES, event_id_for
from chronos_agent.service.storage import PlanRecord, Storage

DONE, FAILED = "done", "failed"
DEFAULT_MEETING_REMINDER_MINUTES = 15  # раздел 1.4
TASK_REMINDER_TIME = time(9, 0)  # раздел 1.4: «утром» это 9:00


@dataclass(frozen=True)
class ReminderPlan:
    """Когда напомнить о созданной записи. `is_default`: время подставил бот, а не пользователь."""

    at: datetime
    is_default: bool


def planned_reminder(item: dict, timezone: str) -> ReminderPlan | None:
    """Напоминание, которое бот поставит для элемента создания встречи или задачи.

    Args:
        item: элемент плана в формате эталона, обязательны `op`, `type`, `start`.
        timezone: часовой пояс пользователя, в нём считается 9:00 для задачи.

    Returns:
        Момент напоминания или None, если элемент не создаёт встречу или задачу. Элемент типа
        `reminder` сам является напоминанием и здесь не учитывается.
    """
    if item["op"] != "create":
        return None
    if item["type"] == "event":
        if item.get("remind"):
            return ReminderPlan(datetime.fromisoformat(item["remind"]), is_default=False)
        start = datetime.fromisoformat(item["start"])
        return ReminderPlan(
            start - timedelta(minutes=DEFAULT_MEETING_REMINDER_MINUTES), is_default=True
        )
    if item["type"] == "task":
        due = date.fromisoformat(item["start"][:10])
        moment = datetime.combine(due, TASK_REMINDER_TIME, tzinfo=ZoneInfo(timezone))
        return ReminderPlan(moment, is_default=True)
    return None


@dataclass(frozen=True)
class ItemResult:
    item_index: int
    status: str
    error: str | None


def execute_plan(
    plan: PlanRecord, calendar: CalendarBackend, storage: Storage, now: datetime
) -> list[ItemResult]:
    """Выполняет все элементы плана и возвращает итог по каждому.

    Ошибка одного элемента не останавливает остальные: пользователь увидит, что именно
    не записалось. `GoogleAuthExpired` пробрасывается наверх, потому что без доступа не
    выполнится ни один элемент.

    Args:
        now: текущий момент, по нему отбрасываются уже прошедшие напоминания по умолчанию.
    """
    snapshot = {entry["id"]: entry for entry in plan.calendar_snapshot}
    results = []
    for index, item in enumerate(plan.items):
        if storage.item_status(plan.plan_id, index) == DONE:
            results.append(ItemResult(index, DONE, None))
            continue
        try:
            external_id = _apply(plan, index, item, snapshot, calendar, storage, now)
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
    now: datetime,
) -> str | None:
    op, kind, title = item["op"], item["type"], item["title"]
    if op == "create":
        reminder = planned_reminder(item, plan.timezone)
        if kind == "task":
            task_id = calendar.create_task(title, date.fromisoformat(item["start"][:10]))
            _add_reminder(storage, plan.user_id, task_id, f"Сегодня срок: {title}", reminder, now)
            return task_id
        start = datetime.fromisoformat(item["start"])
        if kind == "reminder":
            end = start + timedelta(minutes=REMINDER_EVENT_MINUTES)
        else:
            end = datetime.fromisoformat(item["end"])
        event_id = calendar.create_event(event_id_for(plan.plan_id, index), title, start, end, kind)
        if kind == "reminder":
            storage.add_reminder(plan.user_id, event_id, f"Напоминание: {title}", start)
        else:
            _add_reminder(storage, plan.user_id, event_id, f"Скоро встреча: {title}", reminder, now)
        return event_id

    target = item["target"]
    entry = snapshot[target]
    if entry["type"] == "task":
        if op == "update":
            due = date.fromisoformat(item["start"][:10])
            calendar.move_task(target, due)
            moment = datetime.combine(due, TASK_REMINDER_TIME, tzinfo=ZoneInfo(plan.timezone))
            for task_reminder in storage.event_reminders(plan.user_id, target):
                storage.move_reminder(task_reminder["reminder_id"], moment)
        elif op == "delete":
            calendar.delete_task(target)
            storage.drop_event_reminders(plan.user_id, target)
        else:
            calendar.complete_task(target)
            storage.drop_event_reminders(plan.user_id, target)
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


def _add_reminder(
    storage: Storage,
    user_id: int,
    record_id: str,
    text: str,
    reminder: ReminderPlan | None,
    now: datetime,
) -> None:
    """Ставит напоминание. Подставленное ботом время, которое уже прошло, пропускается:
    «скоро встреча» о встрече через пять минут или «сегодня срок» вечером того же дня бесполезны.
    """
    if reminder is None:
        return
    if reminder.is_default and reminder.at <= now:
        return
    storage.add_reminder(user_id, record_id, text, reminder.at)
