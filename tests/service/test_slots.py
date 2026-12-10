"""Подбор свободного времени для встречи, которая пересекается с календарём."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from service_helpers import NOW, TIMEZONE

from chronos_agent.service import slots

ZONE = ZoneInfo(TIMEZONE)


def meeting(start: str, end: str) -> dict:
    return {
        "op": "create",
        "type": "event",
        "title": "Созвон с Петей",
        "start": f"2026-11-11T{start}:00+03:00",
        "end": f"2026-11-11T{end}:00+03:00",
        "remind": f"2026-11-11T{start}:00+03:00",
        "target": None,
    }


def busy(entry_id: str, start: str, end: str, day: str = "2026-11-11") -> dict:
    return {
        "id": entry_id,
        "type": "event",
        "title": f"Занято {entry_id}",
        "start": f"{day}T{start}:00+03:00",
        "end": f"{day}T{end}:00+03:00",
    }


def clock(value: str) -> datetime:
    return datetime.fromisoformat(f"2026-11-11T{value}:00+03:00")


def test_nearest_free_starts_on_same_day() -> None:
    snapshot = [busy("a", "13:00", "14:00"), busy("b", "14:30", "15:30")]

    options = slots.free_starts([meeting("13:00", "14:00")], 0, snapshot, NOW, TIMEZONE)

    assert options == [clock("11:00"), clock("11:30"), clock("12:00")]


def test_free_events_do_not_block_time() -> None:
    reminder = {**busy("r", "12:00", "12:15"), "status": "free"}
    snapshot = [busy("a", "13:00", "14:00"), reminder]

    options = slots.free_starts([meeting("13:00", "14:00")], 0, snapshot, NOW, TIMEZONE)

    assert options == [clock("11:30"), clock("12:00"), clock("14:00")]


def test_other_meetings_of_the_same_plan_are_busy() -> None:
    items = [meeting("13:00", "14:00"), {**meeting("14:00", "15:00"), "title": "Обед"}]

    snapshot = [busy("a", "13:00", "14:00")]

    alone = slots.free_starts(items[:1], 0, snapshot, NOW, TIMEZONE)
    with_lunch = slots.free_starts(items, 0, snapshot, NOW, TIMEZONE)

    assert alone == [clock("11:30"), clock("12:00"), clock("14:00")]
    assert with_lunch == [clock("11:00"), clock("11:30"), clock("12:00")]


def test_past_time_is_not_offered() -> None:
    now = clock("12:10")

    options = slots.free_starts(
        [meeting("13:00", "14:00")], 0, [busy("a", "13:00", "14:00")], now, TIMEZONE
    )

    assert options == [clock("14:00"), clock("14:30"), clock("15:00")]


def test_next_day_when_the_day_is_full() -> None:
    snapshot = [busy("day", "08:00", "22:00")]

    options = slots.free_starts([meeting("13:00", "14:00")], 0, snapshot, NOW, TIMEZONE)

    next_day = [datetime(2026, 11, 12, hour, minute, tzinfo=ZONE) for hour, minute in
                ((8, 0), (8, 30), (9, 0))]  # fmt: skip
    assert options == next_day


def test_alternatives_only_for_conflicting_meetings() -> None:
    items = [meeting("13:00", "14:00"), {**meeting("16:00", "17:00"), "title": "Свободно"}]

    options = slots.alternatives(items, [busy("a", "13:00", "14:00")], NOW, TIMEZONE)

    assert list(options) == [0]


def test_shifted_items_move_end_and_reminder() -> None:
    items = [meeting("13:00", "14:00")]

    moved = slots.shifted_items(items, 0, clock("15:30"), TIMEZONE)

    assert (moved[0]["start"], moved[0]["end"], moved[0]["remind"]) == (
        "2026-11-11T15:30:00+03:00",
        "2026-11-11T16:30:00+03:00",
        "2026-11-11T15:30:00+03:00",
    )
    assert items[0]["start"] == "2026-11-11T13:00:00+03:00"
