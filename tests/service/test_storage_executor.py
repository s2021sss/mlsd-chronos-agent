"""Хранилище и исполнитель плана на календаре в памяти."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from service_helpers import NOW, TIMEZONE

from chronos_agent.service.calendar_backend import CalendarApiError, InMemoryCalendar
from chronos_agent.service.executor import DONE, FAILED, execute_plan
from chronos_agent.service.storage import GoogleTokens, PlanRecord, Storage

USER = 42


def plan_record(items: list[dict], snapshot: list[dict]) -> PlanRecord:
    return PlanRecord(
        plan_id="p1",
        user_id=USER,
        text="текст",
        timezone=TIMEZONE,
        received_at="2026-11-10T07:00:00+00:00",
        calendar_snapshot=snapshot,
        prediction={"outcome": "plan", "items": items},
        outcome="plan",
        status="pending",
        approved_items=None,
        previous_plan_id=None,
    )


MEETING = {
    "op": "create",
    "type": "event",
    "title": "Созвон",
    "start": "2026-11-11T15:00:00+03:00",
    "end": "2026-11-11T16:00:00+03:00",
    "remind": "2026-11-11T14:45:00+03:00",
    "target": None,
    "span": "созвон",
}


def test_tokens_are_encrypted_at_rest(storage: Storage, tmp_path) -> None:
    storage.save_tokens(USER, GoogleTokens("refresh-secret", "access-secret", 123.0))

    raw = sqlite3.connect(tmp_path / "chronos.sqlite3").execute(
        "SELECT refresh_token, access_token FROM users"
    )
    assert all(b"secret" not in value for value in raw.fetchone())
    assert storage.tokens(USER) == GoogleTokens("refresh-secret", "access-secret", 123.0)


def test_oauth_state_is_single_use(storage: Storage) -> None:
    storage.save_oauth_state("s1", USER)
    assert storage.pop_oauth_state("s1") == USER
    assert storage.pop_oauth_state("s1") is None
    assert storage.pop_oauth_state("unknown") is None


def test_plan_status_switches_once(storage: Storage) -> None:
    storage.save_plan(plan_record([MEETING], []), latency_seconds=1.0, trace={})
    assert storage.switch_plan_status("p1", ("pending",), "executing")
    assert not storage.switch_plan_status("p1", ("pending",), "executing")


def test_due_reminders_are_claimed_once(storage: Storage) -> None:
    storage.add_reminder(USER, "e1", "скоро", NOW - timedelta(minutes=1))
    storage.add_reminder(USER, "e2", "позже", NOW + timedelta(hours=1))
    claimed = storage.claim_due_reminders(NOW)
    assert [reminder["text"] for reminder in claimed] == ["скоро"]
    assert storage.claim_due_reminders(NOW) == []


def test_meeting_with_reminder_is_created_once(storage: Storage) -> None:
    calendar = InMemoryCalendar(TIMEZONE)
    plan = plan_record([MEETING], [])

    first = execute_plan(plan, calendar, storage, NOW)
    second = execute_plan(plan, calendar, storage, NOW)

    assert [result.status for result in first + second] == [DONE, DONE]
    assert len(calendar.entries) == 1
    reminders = storage.claim_due_reminders(datetime.fromisoformat("2026-11-11T14:45:00+03:00"))
    assert [reminder["text"] for reminder in reminders] == ["Скоро встреча: Созвон"]


def test_move_shifts_meeting_reminder_and_delete_drops_it(storage: Storage) -> None:
    calendar = InMemoryCalendar(TIMEZONE)
    execute_plan(plan_record([MEETING], []), calendar, storage, NOW)
    snapshot = calendar.snapshot(NOW)
    event_id = snapshot[0]["id"]
    move = {
        "op": "update",
        "type": "event",
        "title": "Созвон",
        "target": event_id,
        "start": "2026-11-11T17:00:00+03:00",
        "end": "2026-11-11T18:00:00+03:00",
    }
    moved = PlanRecord(**{**plan_record([move], snapshot).__dict__, "plan_id": "p2"})

    execute_plan(moved, calendar, storage, NOW)

    assert calendar.entries[0]["start"] == "2026-11-11T17:00:00+03:00"
    early = datetime.fromisoformat("2026-11-11T14:45:00+03:00")
    assert storage.claim_due_reminders(early) == []
    late = storage.claim_due_reminders(datetime.fromisoformat("2026-11-11T16:45:00+03:00"))
    assert len(late) == 1

    execute_plan(plan_record([MEETING], []), calendar, storage, NOW)  # уже выполнен, не дублирует
    delete = {"op": "delete", "type": "event", "title": "Созвон", "target": event_id}
    deleted = PlanRecord(**{**plan_record([delete], snapshot).__dict__, "plan_id": "p3"})
    execute_plan(deleted, calendar, storage, NOW)
    assert calendar.entries == []


def test_task_operations(storage: Storage) -> None:
    calendar = InMemoryCalendar(TIMEZONE)
    create = {"op": "create", "type": "task", "title": "Отчёт", "start": "2026-11-13"}
    execute_plan(plan_record([create], []), calendar, storage, NOW)
    task_id = calendar.entries[0]["id"]
    snapshot = calendar.snapshot(NOW)
    move = {
        "op": "update",
        "type": "task",
        "title": "Отчёт",
        "target": task_id,
        "start": "2026-11-14",
    }
    done = {"op": "complete", "type": "task", "title": "Отчёт", "target": task_id}
    execute_plan(
        PlanRecord(**{**plan_record([move, done], snapshot).__dict__, "plan_id": "p2"}),
        calendar,
        storage,
        NOW,
    )

    assert calendar.entries[0]["start"] == "2026-11-14"
    assert calendar.snapshot(NOW) == []


class FlakyCalendar(InMemoryCalendar):
    def __init__(self) -> None:
        super().__init__(TIMEZONE)
        self.fail = True

    def create_task(self, title, due):
        if self.fail:
            raise CalendarApiError("503", status=503)
        return super().create_task(title, due)


def test_failed_item_is_retried_without_repeating_done_items(storage: Storage) -> None:
    calendar = FlakyCalendar()
    task = {"op": "create", "type": "task", "title": "Отчёт", "start": "2026-11-13"}
    plan = plan_record([MEETING, task], [])

    first = execute_plan(plan, calendar, storage, NOW)
    calendar.fail = False
    second = execute_plan(plan, calendar, storage, NOW)

    assert [result.status for result in first] == [DONE, FAILED]
    assert [result.status for result in second] == [DONE, DONE]
    assert sorted(entry["type"] for entry in calendar.entries) == ["event", "task"]


def test_parallel_reads_and_writes_do_not_mix_rows(storage: Storage) -> None:
    """Регрессия из нагрузочного теста: при общем соединении строки читались вне блокировки,
    и под нагрузкой `plan()` получал пустую строку чужого запроса."""
    threads_count, plans_per_thread = 8, 100

    def worker(thread_index: int) -> None:
        for number in range(plans_per_thread):
            plan_id = f"t{thread_index}-{number}"
            record = PlanRecord(**{**plan_record([MEETING], []).__dict__, "plan_id": plan_id})
            storage.save_plan(record, latency_seconds=1.0, trace={})
            assert storage.plan(plan_id).plan_id == plan_id
            storage.claim_due_reminders(NOW)

    with ThreadPoolExecutor(threads_count) as pool:
        list(pool.map(worker, range(threads_count)))


def test_task_reminder_follows_due_date_and_is_dropped_on_complete(storage: Storage) -> None:
    calendar = InMemoryCalendar(TIMEZONE)
    create = {"op": "create", "type": "task", "title": "Отчёт", "start": "2026-11-13"}
    execute_plan(plan_record([create], []), calendar, storage, NOW)
    task_id = calendar.entries[0]["id"]
    move = {"op": "update", "type": "task", "title": "Отчёт", "target": task_id}
    move["start"] = "2026-11-14"
    snapshot = calendar.snapshot(NOW)
    execute_plan(
        PlanRecord(**{**plan_record([move], snapshot).__dict__, "plan_id": "p2"}),
        calendar,
        storage,
        NOW,
    )

    assert storage.claim_due_reminders(datetime.fromisoformat("2026-11-13T09:00:00+03:00")) == []
    due_day = storage.claim_due_reminders(datetime.fromisoformat("2026-11-14T09:00:00+03:00"))
    assert [reminder["text"] for reminder in due_day] == ["Сегодня срок: Отчёт"]


def test_completed_task_has_no_reminder(storage: Storage) -> None:
    calendar = InMemoryCalendar(TIMEZONE)
    create = {"op": "create", "type": "task", "title": "Отчёт", "start": "2026-11-13"}
    execute_plan(plan_record([create], []), calendar, storage, NOW)
    done = {"op": "complete", "type": "task", "title": "Отчёт"}
    done["target"] = calendar.entries[0]["id"]
    snapshot = calendar.snapshot(NOW)
    execute_plan(
        PlanRecord(**{**plan_record([done], snapshot).__dict__, "plan_id": "p2"}),
        calendar,
        storage,
        NOW,
    )

    assert storage.claim_due_reminders(datetime.fromisoformat("2026-11-14T00:00:00+03:00")) == []


def test_default_reminder_in_the_past_is_skipped(storage: Storage) -> None:
    calendar = InMemoryCalendar(TIMEZONE)
    soon = {**MEETING, "remind": None}
    soon["start"] = (NOW + timedelta(minutes=5)).isoformat()
    soon["end"] = (NOW + timedelta(minutes=60)).isoformat()

    execute_plan(plan_record([soon], []), calendar, storage, NOW)

    assert len(calendar.entries) == 1
    assert storage.claim_due_reminders(NOW + timedelta(hours=1)) == []
