"""Разбор и сравнение моментов времени из эталона и предсказаний."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo


def parse_moment(value: str | None, tz: str) -> datetime | None:
    """Момент в UTC. Наивное время считается временем пользователя."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo(tz))
    return moment.astimezone(UTC).replace(second=0, microsecond=0)


def parse_day(value: str | None, tz: str) -> date | None:
    """День в часовом поясе пользователя: срок задачи сравнивается с точностью до дня."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(ZoneInfo(tz))
    return moment.date()
