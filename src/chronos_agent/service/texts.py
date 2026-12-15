"""Тексты ответов бота: план, уточняющий вопрос, ответ о расписании.

Предупреждения из раздела 1.4: пересечение новой встречи с занятым временем и участники,
которые получат уведомление об изменении. Время напоминания, подставленное ботом, помечается
«по умолчанию», а части сообщения, которые не удалось разобрать, перечисляются отдельно.
"""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from chronos_agent.common.plan_schema import PlanError, resolve_date
from chronos_agent.service import slots
from chronos_agent.service.executor import DEFAULT_MEETING_REMINDER_MINUTES, TASK_REMINDER_TIME

WEEKDAYS_SHORT = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
TYPE_NAMES = {"event": "Встреча", "task": "Задача", "reminder": "Напоминание"}
OP_NAMES = {"update": "Перенести", "delete": "Удалить", "complete": "Отметить выполненной"}
SERIES_CHANGE = "series_confirmation"
MISSING_QUESTIONS = {
    "start": "На какое время или день это поставить?",
    "date": "На какой день это поставить?",
    "title": "Что именно запланировать?",
    "target": "Какую запись изменить? Напишите название или дату.",
    # Изменение всей серии не входит в первую итерацию (раздел 1.3 дизайн-документа).
    SERIES_CHANGE: (
        "Менять всю серию повторяющихся встреч я пока не умею. Могу перенести или отменить одну "
        "встречу из серии: напишите, какую именно."
    ),
}
GENERIC_QUESTION = "Не хватает деталей. Уточните, пожалуйста, что и когда запланировать."
UNSUPPORTED_TEXT = (
    "Это я пока не умею. Могу создать встречу, задачу или напоминание, перенести или отменить "
    "запись и рассказать, что у вас в календаре."
)


def _day_label(day: date) -> str:
    return f"{WEEKDAYS_SHORT[day.weekday()]} {day:%d.%m}"


def describe_item(item: dict, zone: ZoneInfo) -> str:
    kind = TYPE_NAMES[item["type"]]
    title = f"«{item['title']}»"
    if item["op"] in ("delete", "complete"):
        return f"{OP_NAMES[item['op']]}: {kind.lower()} {title}"
    if item["type"] == "task":
        when = f"срок {_day_label(date.fromisoformat(item['start'][:10]))}"
    else:
        start = slots.moment(item["start"], zone)
        when = f"{_day_label(start.date())} {start:%H:%M}"
        if item.get("end"):
            when += f"–{slots.moment(item['end'], zone):%H:%M}"
        if item.get("default_duration"):
            when += " (длительность по умолчанию)"
    text = f"{kind} {title}, {when}"
    if item.get("remind"):
        lead = slots.moment(item["start"], zone) - slots.moment(item["remind"], zone)
        minutes = int(lead.total_seconds() // 60)
        text += f", напомню за {minutes} мин"
    elif item["op"] == "create" and item["type"] == "event":
        text += f", напомню за {DEFAULT_MEETING_REMINDER_MINUTES} мин (по умолчанию)"
    elif item["op"] == "create" and item["type"] == "task":
        text += f", напомню в {TASK_REMINDER_TIME:%H:%M} в день срока"
    if item["op"] == "update":
        text = f"{OP_NAMES['update']}: {text}"
    return text


def slot_label(start: datetime, meeting_day: date) -> str:
    """Подпись варианта переноса: только время, если день тот же, иначе день и время."""
    if start.date() == meeting_day:
        return f"{start:%H:%M}"
    return f"{_day_label(start.date())} {start:%H:%M}"


def plan_text(
    items: list[dict],
    snapshot: list[dict],
    timezone: str,
    free_options: dict[int, list[datetime]],
    notes: list[str],
) -> str:
    """Текст плана с предупреждениями о пересечениях и вариантами свободного времени.

    Args:
        free_options: результат `slots.alternatives`, варианты переноса для встреч плана.
        notes: строки после плана: что не разобрано и какие записи бот менять не стал.
    """
    zone = ZoneInfo(timezone)
    by_id = {entry["id"]: entry for entry in snapshot}
    lines = ["Предлагаю:"]
    for index, item in enumerate(items):
        lines.append(f"{index + 1}. {describe_item(item, zone)}")
        overlaps = slots.overlapping_titles(item, snapshot, zone)
        if overlaps:
            lines.append(f"   пересекается с: {', '.join(overlaps)}")
        if index in free_options:
            meeting_day = slots.moment(item["start"], zone).date()
            options = [slot_label(start, meeting_day) for start in free_options[index]]
            if options:
                lines.append(f"   свободно: {', '.join(options)}")
            else:
                lines.append("   свободного времени в этот и следующий день нет")
        target = by_id.get(item.get("target") or "")
        if target and target.get("attendees") and item["op"] in ("update", "delete"):
            lines.append("   участники получат уведомление об изменении")
    lines += notes
    return "\n".join(lines)


def unparsed_note(fragments: list[str]) -> str | None:
    """Строка о частях сообщения, которые не превратились в элементы плана."""
    quoted = [f"«{fragment}»" for fragment in fragments if fragment]
    if not quoted:
        return None
    return f"Не разобрал: {', '.join(quoted)}. Напишите это отдельным сообщением."


def foreign_note(titles: list[str]) -> str:
    """Строка о встречах, которые бот не меняет, потому что их организатор другой человек."""
    quoted = ", ".join(f"«{title}»" for title in titles)
    return (
        f"Не меняю {quoted}: организатор другой человек, перенести или отменить "
        "встречу может только он."
    )


def confirm_text(items: list[dict], failed_indexes: set[int], timezone: str) -> str:
    """Итог выполнения плана: что записано в календарь и какие пункты не получились.

    Args:
        items: элементы плана в исходном порядке, их номера совпадают с номерами в плане.
        failed_indexes: индексы элементов (с нуля), которые не удалось выполнить.
        timezone: часовой пояс пользователя для показа времени.
    """
    zone = ZoneInfo(timezone)
    numbered = list(enumerate(items, start=1))
    done = [(number, item) for number, item in numbered if number - 1 not in failed_indexes]
    failed = [(number, item) for number, item in numbered if number - 1 in failed_indexes]
    if not failed:
        lines = ["Готово, внёс в календарь:"]
    else:
        lines = [f"Внёс в календарь {len(done)} из {len(items)}:"] if done else []
    lines += [f"{number}. {describe_item(item, zone)}" for number, item in done]
    if failed:
        lines.append("Не получилось:")
        lines += [f"{number}. {describe_item(item, zone)}" for number, item in failed]
        lines.append("Нажмите «Подтвердить» ещё раз, чтобы повторить.")
    return "\n".join(lines)


def clarify_text(missing: list[str]) -> str:
    questions = [MISSING_QUESTIONS[name] for name in missing if name in MISSING_QUESTIONS]
    return " ".join(questions) if questions else GENERIC_QUESTION


def answer_text(window: dict | None, snapshot: list[dict], now: datetime, timezone: str) -> str:
    """Записи календаря в окне, о котором спросил пользователь. Без окна берётся сегодня."""
    zone = ZoneInfo(timezone)
    today = now.astimezone(zone).date()
    window = window or {}
    try:
        day = resolve_date(window.get("date"), today) or today
    except PlanError:
        day = today
    start = datetime.combine(day, _clock(window.get("from"), time(0, 0)), tzinfo=zone)
    end = datetime.combine(day, _clock(window.get("to"), time(23, 59)), tzinfo=zone)
    found = []
    for entry in snapshot:
        if entry["type"] == "task":
            if date.fromisoformat(entry["start"][:10]) == day:
                found.append((start, f"задача «{entry['title']}»"))
            continue
        entry_start = slots.moment(entry["start"], zone)
        entry_end = slots.moment(entry["end"], zone) if entry.get("end") else entry_start
        if entry_start <= end and entry_end >= start:
            found.append((entry_start, f"{entry_start:%H:%M} {entry['title']}"))
    header = f"{_day_label(day)}"
    if window.get("from") or window.get("to"):
        header += f", {start:%H:%M}–{end:%H:%M}"
    if not found:
        return f"{header}: свободно."
    lines = [f"{header}:"] + [line for _, line in sorted(found, key=lambda pair: pair[0])]
    return "\n".join(lines)


def _clock(value: str | None, fallback: time) -> time:
    if not value:
        return fallback
    try:
        hours, minutes = (int(part) for part in str(value).split(":"))
        return time(hours, minutes)
    except ValueError:
        return fallback
