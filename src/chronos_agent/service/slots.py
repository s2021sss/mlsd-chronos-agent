"""Подбор свободного времени для встречи, которая пересекается с календарём (раздел 2.2).

Поиск делает код без LLM: он работает по снимку календаря, сохранённому вместе с планом, поэтому
варианты в сообщении и проверка нажатой кнопки «Перенести на …» считаются по одним данным.

Правила поиска:
- длительность встречи сохраняется;
- время ищется в рабочие часы 8:00–22:00 с шагом 30 минут и не раньше текущего момента;
- занятым считается событие календаря без статуса «свободен» и другие встречи этого же плана;
- сначала берутся ближайшие к запрошенному времени варианты того же дня, а если в этот день
  свободного времени нет, то самые ранние варианты следующего дня.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

WORK_DAY_START = time(8, 0)
WORK_DAY_END = time(22, 0)
SLOT_STEP = timedelta(minutes=30)
SLOT_OPTIONS = 3


def moment(value: str, zone: ZoneInfo) -> datetime:
    """Время из ISO-строки плана или снимка в часовом поясе пользователя."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone)
    return parsed.astimezone(zone)


def _is_new_meeting(item: dict) -> bool:
    return item["op"] == "create" and item["type"] == "event" and bool(item.get("end"))


def _busy_entries(snapshot: list[dict]) -> list[dict]:
    return [
        entry
        for entry in snapshot
        if entry["type"] == "event" and entry.get("status") != "free" and entry.get("end")
    ]


def overlapping_titles(item: dict, snapshot: list[dict], zone: ZoneInfo) -> list[str]:
    """Названия занятых событий календаря, с которыми пересекается новая встреча."""
    if not _is_new_meeting(item):
        return []
    start, end = moment(item["start"], zone), moment(item["end"], zone)
    return [
        entry["title"]
        for entry in _busy_entries(snapshot)
        if moment(entry["start"], zone) < end and start < moment(entry["end"], zone)
    ]


def _busy_intervals(
    items: list[dict], index: int, snapshot: list[dict], zone: ZoneInfo
) -> list[tuple[datetime, datetime]]:
    intervals = [
        (moment(entry["start"], zone), moment(entry["end"], zone))
        for entry in _busy_entries(snapshot)
    ]
    intervals += [
        (moment(other["start"], zone), moment(other["end"], zone))
        for other_index, other in enumerate(items)
        if other_index != index and _is_new_meeting(other)
    ]
    return intervals


def _day_candidates(
    day: date,
    duration: timedelta,
    busy: list[tuple[datetime, datetime]],
    now: datetime,
    zone: ZoneInfo,
) -> list[datetime]:
    candidate = datetime.combine(day, WORK_DAY_START, tzinfo=zone)
    day_end = datetime.combine(day, WORK_DAY_END, tzinfo=zone)
    free = []
    while candidate + duration <= day_end:
        finish = candidate + duration
        is_free = all(not (start < finish and candidate < end) for start, end in busy)
        if candidate >= now and is_free:
            free.append(candidate)
        candidate += SLOT_STEP
    return free


def free_starts(
    items: list[dict], index: int, snapshot: list[dict], now: datetime, timezone: str
) -> list[datetime]:
    """Начала свободных интервалов для встречи `items[index]`, по возрастанию времени.

    Args:
        items: все элементы плана, их встречи тоже считаются занятым временем.
        index: номер встречи в `items`, для которой ищется время.
        snapshot: снимок календаря, по которому строился план.
        now: текущий момент, варианты в прошлом не предлагаются.
        timezone: часовой пояс пользователя, в нём считаются рабочие часы.

    Returns:
        Не больше `SLOT_OPTIONS` вариантов. Пустой список, если свободного времени нет ни в
        день встречи, ни на следующий день.
    """
    zone = ZoneInfo(timezone)
    item = items[index]
    requested = moment(item["start"], zone)
    duration = moment(item["end"], zone) - requested
    busy = _busy_intervals(items, index, snapshot, zone)
    local_now = now.astimezone(zone)
    same_day = _day_candidates(requested.date(), duration, busy, local_now, zone)
    if same_day:
        nearest = sorted(same_day, key=lambda start: abs(start - requested))[:SLOT_OPTIONS]
        return sorted(nearest)
    next_day = requested.date() + timedelta(days=1)
    return _day_candidates(next_day, duration, busy, local_now, zone)[:SLOT_OPTIONS]


def alternatives(
    items: list[dict], snapshot: list[dict], now: datetime, timezone: str
) -> dict[int, list[datetime]]:
    """Варианты переноса для каждой новой встречи плана, которая пересекается с календарём.

    Returns:
        Словарь «номер элемента в плане → варианты начала». Встречи без пересечений в нём нет.
    """
    zone = ZoneInfo(timezone)
    return {
        index: free_starts(items, index, snapshot, now, timezone)
        for index, item in enumerate(items)
        if overlapping_titles(item, snapshot, zone)
    }


def shifted_items(items: list[dict], index: int, new_start: datetime, timezone: str) -> list[dict]:
    """Копия плана, в которой встреча `items[index]` перенесена на `new_start`.

    Конец встречи и напоминание сдвигаются на ту же величину, остальные элементы не меняются.
    """
    zone = ZoneInfo(timezone)
    item = dict(items[index])
    shift = new_start.astimezone(zone) - moment(item["start"], zone)
    for key in ("start", "end", "remind"):
        if item.get(key):
            item[key] = (moment(item[key], zone) + shift).isoformat()
    return [item if position == index else other for position, other in enumerate(items)]
