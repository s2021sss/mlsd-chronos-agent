"""Поведение, которое закрывает замечания независимых проверок дизайн-документа: неразобранные
части сообщения, чужие встречи, срок и лимит токенов агента, связь исправления с планом,
маскирование контактов."""

from __future__ import annotations

from datetime import datetime

import pytest
from service_helpers import NOW, TIMEZONE, meeting_submit, scripted_agent

from chronos_agent.agent.loop import AgentDeadlineExceeded
from chronos_agent.common.plan_schema import to_prediction
from chronos_agent.service.api import hashed_user
from chronos_agent.service.core import ChronosService, MemoryCalendars
from chronos_agent.service.privacy import mask_contacts
from chronos_agent.service.storage import Storage

USER = 7
TEXT = "завтра в 15 созвон с Петей, купить хлеб"
FOREIGN_MEETING = {
    "id": "boss",
    "type": "event",
    "title": "Планёрка",
    "start": "2026-11-12T10:00:00+03:00",
    "end": "2026-11-12T10:30:00+03:00",
    "attendees": True,
    "foreign": True,
}


def service(storage: Storage, submits: list[dict]) -> ChronosService:
    return ChronosService(storage, MemoryCalendars(TIMEZONE), scripted_agent(submits), lambda: NOW)


def meeting_and_undated_task() -> dict:
    submit = meeting_submit("завтра в 15 созвон с Петей", 1, "15:00", None)
    submit["items"].append(
        {"op": "create", "type": "task", "title": "Купить хлеб", "span": "купить хлеб"}
    )
    return submit


def move_foreign_submit() -> dict:
    return {
        "outcome": "plan",
        "items": [
            {
                "op": "update",
                "type": "event",
                "title": "Планёрка",
                "target": "boss",
                "date": {"relative_days": 3},
                "time": "11:00",
                "span": "перенеси планёрку",
            }
        ],
    }


def test_partial_plan_names_unparsed_fragment(storage: Storage) -> None:
    chronos = service(storage, [meeting_and_undated_task(), meeting_and_undated_task()])

    reply = chronos.handle_message(USER, TEXT)

    assert reply.kind == "plan"
    assert len(reply.items) == 1
    assert "Не разобрал: «купить хлеб»" in reply.text


def test_meeting_of_another_organizer_is_not_changed(storage: Storage) -> None:
    chronos = service(storage, [move_foreign_submit()])
    chronos.calendars.for_user(USER).entries.append(dict(FOREIGN_MEETING))

    reply = chronos.handle_message(USER, "перенеси планёрку на пятницу в 11")

    assert reply.kind == "status"
    assert reply.text.startswith("Не меняю «Планёрка»")
    assert chronos.calendars.for_user(USER).entries[0]["start"] == FOREIGN_MEETING["start"]


def test_foreign_change_is_dropped_but_other_items_stay(storage: Storage) -> None:
    submit = move_foreign_submit()
    submit["items"] += meeting_submit("завтра в 15 созвон с Петей", 1, "15:00", None)["items"]
    chronos = service(storage, [submit])
    calendar = chronos.calendars.for_user(USER)
    calendar.entries.append(dict(FOREIGN_MEETING))

    reply = chronos.handle_message(USER, "перенеси планёрку, завтра в 15 созвон с Петей")
    chronos.confirm(USER, reply.plan_id)

    assert [item["op"] for item in reply.items] == ["create"]
    assert "Не меняю «Планёрка»" in reply.text
    assert calendar.entries[0]["start"] == FOREIGN_MEETING["start"]
    assert len(calendar.entries) == 2


def test_edit_links_follow_up_and_new_message_supersedes(storage: Storage) -> None:
    chronos = service(
        storage,
        [
            meeting_submit("завтра в 15 созвон с Петей", 1, "15:00", None),
            meeting_submit("в 16", 1, "16:00", None),
            meeting_submit("в 17", 1, "17:00", None),
        ],
    )
    first = chronos.handle_message(USER, "завтра в 15 созвон с Петей")
    chronos.edit(USER, first.plan_id)
    second = chronos.handle_message(USER, "в 16")
    chronos.handle_message(USER, "в 17")

    assert storage.plan(second.plan_id).previous_plan_id == first.plan_id
    assert storage.plan(second.plan_id).status == "superseded"


def test_agent_over_deadline_asks_to_retry_and_keeps_context(storage: Storage) -> None:
    chronos = service(storage, [{"outcome": "clarify", "missing": ["start"]}])
    chronos.handle_message(USER, "созвон с Петей")
    chronos.agent.deadline_seconds = -1

    reply = chronos.handle_message(USER, "завтра в 15")

    assert reply.kind == "error"
    assert storage.pop_pending_context(USER) == ("созвон с Петей", None)


def test_agent_deadline_raises() -> None:
    agent = scripted_agent([meeting_submit("созвон", 1, "15:00", None)])
    agent.deadline_seconds = -1
    example = {"id": "x", "text": "созвон", "now": NOW.isoformat(), "timezone": TIMEZONE}
    with pytest.raises(AgentDeadlineExceeded):
        agent(example)


def test_max_output_tokens_is_sent_only_when_set() -> None:
    example = {"id": "x", "text": "созвон", "now": NOW.isoformat(), "timezone": TIMEZONE}
    offline = scripted_agent([meeting_submit("созвон", 1, "15:00", None)])
    service_agent = scripted_agent([meeting_submit("созвон", 1, "15:00", None)])
    service_agent.max_output_tokens = 8192

    offline(example)
    service_agent(example)

    assert "max_tokens" not in offline.llm.params[0]
    assert service_agent.llm.params[0]["max_tokens"] == 8192


def test_log_user_tag_depends_on_secret() -> None:
    assert hashed_user(USER, "secret-a") != hashed_user(USER, "secret-b")
    assert hashed_user(USER, "secret-a") == hashed_user(USER, "secret-a")
    assert len(hashed_user(USER, "secret-a")) == 12


def test_default_meeting_reminder_is_shown_and_sent(storage: Storage) -> None:
    chronos = service(storage, [meeting_submit("завтра в 15 созвон с Петей", 1, "15:00", None)])

    reply = chronos.handle_message(USER, "завтра в 15 созвон с Петей")
    chronos.confirm(USER, reply.plan_id)

    assert "напомню за 15 мин (по умолчанию)" in reply.text
    due = storage.claim_due_reminders(datetime.fromisoformat("2026-11-11T14:45:00+03:00"))
    assert [reminder["text"] for reminder in due] == ["Скоро встреча: Созвон с Петей"]


@pytest.mark.parametrize(
    ("raw", "masked"),
    [
        ("позвонить Пете +7 (912) 345-67-89", "позвонить Пете [телефон]"),
        ("номер 8 912 345 67 89 завтра", "номер [телефон] завтра"),
        ("написать petya.ivanov@mail.ru в 15:00", "написать [почта] в 15:00"),
        ("созвон 12.11 в 15:00 на 90 минут", "созвон 12.11 в 15:00 на 90 минут"),
    ],
)
def test_contacts_are_masked_but_dates_and_times_stay(raw: str, masked: str) -> None:
    assert mask_contacts(raw) == masked


def test_agent_and_log_see_masked_message(storage: Storage) -> None:
    submit = meeting_submit("завтра в 15 созвон с Петей", 1, "15:00", None)
    chronos = service(storage, [submit])

    reply = chronos.handle_message(USER, "завтра в 15 созвон с Петей, его номер +79123456789")

    assert "+7912" not in chronos.agent.llm.requests[0][-1]["content"]
    assert storage.plan(reply.plan_id).text.endswith("его номер [телефон]")


def test_move_without_known_end_marks_default_duration() -> None:
    raw = {
        "outcome": "plan",
        "items": [
            {
                "op": "update",
                "type": "event",
                "title": "Планёрка",
                "target": "boss",
                "date": {"relative_days": 3},
                "time": "11:00",
                "span": "перенеси планёрку",
            }
        ],
    }
    meeting = {**FOREIGN_MEETING, "end": None}
    example = {
        "id": "x",
        "text": "перенеси планёрку на пятницу в 11",
        "now": NOW.isoformat(),
        "timezone": TIMEZONE,
        "calendar": [meeting],
    }

    item = to_prediction(raw, example)["items"][0]

    assert item["default_duration"] is True


def test_series_change_is_declined_without_keeping_context(storage: Storage) -> None:
    chronos = service(storage, [{"outcome": "clarify", "missing": ["series_confirmation"]}])

    reply = chronos.handle_message(USER, "перенеси все планерки на 11")

    assert reply.text.startswith("Менять всю серию повторяющихся встреч я пока не умею.")
    assert storage.pop_pending_context(USER) == (None, None)
