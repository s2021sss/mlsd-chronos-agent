"""Сквозные сценарии: агент из HW3 с подменённой LLM, календарь в памяти, HTTP API."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import httpx
import openai
import pytest
from fastapi.testclient import TestClient
from service_helpers import NOW, TIMEZONE, ScriptedLLM, meeting_submit, scripted_agent

from chronos_agent.service import api as api_module
from chronos_agent.service import core, texts
from chronos_agent.service import storage as storage_module
from chronos_agent.service.api import create_app
from chronos_agent.service.core import ChronosService, MemoryCalendars, NotConnected
from chronos_agent.service.google_api import GoogleAuthExpired
from chronos_agent.service.settings import Settings
from chronos_agent.service.storage import GoogleTokens, Storage

USER = 7
TEXT = "завтра в 15 созвон с Петей"


def service(storage: Storage, submits: list[dict]) -> ChronosService:
    return ChronosService(storage, MemoryCalendars(TIMEZONE), scripted_agent(submits), lambda: NOW)


def test_plan_confirm_writes_calendar_once(storage: Storage) -> None:
    chronos = service(storage, [meeting_submit(TEXT, 1, "15:00", 15)])

    reply = chronos.handle_message(USER, TEXT)

    assert reply.kind == "plan"
    assert (
        "Встреча «Созвон с Петей», ср 11.11 15:00–16:00 (длительность по умолчанию), "
        "напомню за 15 мин" in reply.text
    )
    assert chronos.calendars.for_user(USER).entries == []
    assert chronos.confirm(USER, reply.plan_id).text == (
        "Готово, внёс в календарь:\n"
        "1. Встреча «Созвон с Петей», ср 11.11 15:00–16:00 (длительность по умолчанию), "
        "напомню за 15 мин"
    )
    assert chronos.confirm(USER, reply.plan_id).text == "Этот план уже обработан."
    assert len(chronos.calendars.for_user(USER).entries) == 1
    saved = storage.plan(reply.plan_id)
    assert saved.status == "done"
    assert saved.calendar_snapshot == []


def test_foreign_user_cannot_confirm(storage: Storage) -> None:
    chronos = service(storage, [meeting_submit(TEXT, 1, "15:00", None)])
    plan_id = chronos.handle_message(USER, TEXT).plan_id
    assert chronos.confirm(USER + 1, plan_id).text == "План не найден."


def test_clarify_answer_is_merged_with_question(storage: Storage) -> None:
    question = {"outcome": "clarify", "missing": ["start"]}
    full = "созвон с Петей\nзавтра в 15"
    chronos = service(storage, [question, meeting_submit("завтра в 15", 1, "15:00", None)])

    first = chronos.handle_message(USER, "созвон с Петей")
    second = chronos.handle_message(USER, "завтра в 15")

    assert first.kind == "clarify"
    assert first.text == "На какое время или день это поставить?"
    assert second.kind == "plan"
    assert storage.plan(second.plan_id).text == full
    assert full in chronos.agent.llm.requests[-1][-1]["content"]


def test_edit_and_new_message_close_old_plan(storage: Storage) -> None:
    chronos = service(
        storage,
        [meeting_submit(TEXT, 1, "15:00", None), meeting_submit("в 16", 1, "16:00", None)],
    )
    old = chronos.handle_message(USER, TEXT)
    assert chronos.edit(USER, old.plan_id).kind == "status"
    new = chronos.handle_message(USER, "в 16")

    assert storage.plan(old.plan_id).status == "edited"
    assert storage.plan(new.plan_id).text == f"{TEXT}\nИсправление:\nв 16"
    assert chronos.cancel(USER, new.plan_id).text.startswith("Отменил")


def test_answer_lists_calendar(storage: Storage) -> None:
    chronos = service(
        storage, [{"outcome": "answer", "answer_window": {"date": {"relative_days": 1}}}]
    )
    calendar = chronos.calendars.for_user(USER)
    calendar.entries.append(
        {
            "id": "e1",
            "type": "event",
            "title": "Врач",
            "start": "2026-11-11T09:00:00+03:00",
            "end": "2026-11-11T10:00:00+03:00",
        }
    )
    reply = chronos.handle_message(USER, "что у меня завтра")
    assert reply.text == "ср 11.11:\n09:00 Врач"


class DisconnectedCalendars(MemoryCalendars):
    def for_user(self, user_id: int):
        raise NotConnected("нет токена")

    def connect_url(self, user_id: int) -> str:
        return "https://accounts.google.com/auth"


def test_not_connected_user_gets_link(storage: Storage) -> None:
    chronos = ChronosService(
        storage, DisconnectedCalendars(TIMEZONE), scripted_agent([]), lambda: NOW
    )
    reply = chronos.handle_message(USER, TEXT)
    assert (reply.kind, reply.url) == ("connect", "https://accounts.google.com/auth")


class RevokedCalendars(DisconnectedCalendars):
    """Токены сохранены, но Google уже не принимает access-токен (доступ отозван)."""

    def for_user(self, user_id: int):
        calendar = MemoryCalendars(TIMEZONE).for_user(user_id)

        def rejected(*args, **kwargs):
            raise GoogleAuthExpired("access-токен не принят")

        calendar.snapshot = rejected
        return calendar


def test_revoked_access_forgets_tokens_and_sends_link(storage: Storage) -> None:
    storage.save_tokens(USER, GoogleTokens("refresh", "access", 4_102_444_800))
    chronos = ChronosService(storage, RevokedCalendars(TIMEZONE), scripted_agent([]), lambda: NOW)

    reply = chronos.handle_message(USER, TEXT)

    assert (reply.kind, reply.url) == ("connect", "https://accounts.google.com/auth")
    assert storage.tokens(USER) is None


class BrokenLLM(ScriptedLLM):
    def chat(self, messages, tools, run, **params):
        request = httpx.Request("POST", "https://llm")
        raise openai.APITimeoutError(request=request)


def test_model_timeout_keeps_context(storage: Storage) -> None:
    chronos = service(storage, [{"outcome": "clarify", "missing": ["start"]}])
    chronos.handle_message(USER, "созвон с Петей")
    chronos.agent.llm = BrokenLLM([])

    reply = chronos.handle_message(USER, "завтра в 15")

    assert reply.kind == "error"
    assert storage.pop_pending_context(USER) == ("созвон с Петей", None)


@pytest.fixture
def client(tmp_path: Path):
    settings = Settings.from_env(
        {
            "CHRONOS_API_TOKEN": "secret",
            "CHRONOS_CALENDAR": "memory",
            "CHRONOS_LLM": "stub",
            "CHRONOS_DATABASE": str(tmp_path / "api.sqlite3"),
        }
    )

    def builder(settings: Settings, http: httpx.Client) -> ChronosService:
        storage = Storage(settings.database_path, None)
        agent = scripted_agent([meeting_submit(TEXT, 1, "15:00", None)])
        return ChronosService(storage, MemoryCalendars(TIMEZONE), agent, lambda: NOW)

    with TestClient(create_app(lambda: settings, builder)) as test_client:
        yield test_client


def test_api_requires_token(client: TestClient) -> None:
    response = client.post("/v1/messages", json={"user_id": USER, "text": TEXT})
    assert response.status_code == 401
    assert client.get("/health").json() == {"status": "ok"}


def test_api_message_confirm_and_metrics(client: TestClient) -> None:
    headers = {"X-Api-Token": "secret"}
    plan = client.post("/v1/messages", json={"user_id": USER, "text": TEXT}, headers=headers)
    plan_id = plan.json()["plan_id"]
    confirm = client.post(f"/v1/plans/{plan_id}/confirm", json={"user_id": USER}, headers=headers)

    assert plan.json()["kind"] == "plan"
    assert confirm.json()["text"].startswith("Готово, внёс в календарь:\n1. Встреча")
    assert 'chronos_messages_total{kind="plan"}' in client.get("/metrics").text
    assert client.post("/v1/reminders/claim", headers=headers).json() == []


def test_settings_require_google_secrets() -> None:
    with pytest.raises(ValueError, match="GOOGLE_CLIENT_SECRET_FILE"):
        Settings.from_env({"CHRONOS_API_TOKEN": "x", "CHRONOS_LLM": "stub"})


def test_context_does_not_grow_after_repeated_questions(storage: Storage) -> None:
    question = {"outcome": "clarify", "missing": ["start"]}
    chronos = service(storage, [question, question, question])

    for text in ["созвон с Петей", "вернуть книгу", "свободен ли я в четверг"]:
        chronos.handle_message(USER, text)

    last_request = chronos.agent.llm.requests[-1][-1]["content"]
    assert last_request.endswith("вернуть книгу\nсвободен ли я в четверг")
    assert "созвон с Петей" not in last_request


def test_daily_message_limit(storage: Storage, monkeypatch) -> None:
    monkeypatch.setattr("chronos_agent.service.core.DAILY_MESSAGE_LIMIT", 2)
    question = {"outcome": "clarify", "missing": ["start"]}
    chronos = service(storage, [question, question])

    kinds = [chronos.handle_message(USER, "созвон").kind for _ in range(3)]

    assert kinds == ["clarify", "clarify", "limit"]
    assert len(chronos.agent.llm.requests) == 2


def test_telegram_notify_retries_network_error(monkeypatch) -> None:
    attempts: list[str] = []

    def telegram(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        if len(attempts) == 1:
            raise httpx.ConnectError("сеть недоступна", request=request)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(api_module.time, "sleep", lambda seconds: None)
    with httpx.Client(transport=httpx.MockTransport(telegram)) as http:
        delivered = api_module._notify(
            "bot-token", http, USER, "user-tag", "Google Calendar подключён."
        )

    assert delivered is True
    assert attempts == ["/botbot-token/sendMessage", "/botbot-token/sendMessage"]


def test_telegram_notify_gives_up_after_attempts(monkeypatch) -> None:
    def telegram(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502)

    monkeypatch.setattr(api_module.time, "sleep", lambda seconds: None)
    with httpx.Client(transport=httpx.MockTransport(telegram)) as http:
        assert api_module._notify("bot-token", http, USER, "user-tag", "текст") is False


def test_confirm_text_lists_done_and_failed_items() -> None:
    meeting = {"op": "create", "type": "event", "title": "Созвон", "start": "2026-11-11T15:00"}
    task = {"op": "create", "type": "task", "title": "Отчёт", "start": "2026-11-13"}

    text = texts.confirm_text([meeting, task], {1}, TIMEZONE)

    assert text == (
        "Внёс в календарь 1 из 2:\n"
        "1. Встреча «Созвон», ср 11.11 15:00, напомню за 15 мин (по умолчанию)\n"
        "Не получилось:\n"
        "2. Задача «Отчёт», срок пт 13.11, напомню в 09:00 в день срока\n"
        "Нажмите «Подтвердить» ещё раз, чтобы повторить."
    )


BUSY_AT_FIFTEEN = {
    "id": "katya",
    "type": "event",
    "title": "Созвон с Катей",
    "start": "2026-11-11T15:00:00+03:00",
    "end": "2026-11-11T16:00:00+03:00",
}


def test_conflict_offers_free_slots_and_move_executes(storage: Storage) -> None:
    chronos = service(storage, [meeting_submit(TEXT, 1, "15:00", 15)])
    chronos.calendars.for_user(USER).entries.append(dict(BUSY_AT_FIFTEEN))

    reply = chronos.handle_message(USER, TEXT)

    assert "пересекается с: Созвон с Катей\n   свободно: 13:30, 14:00, 16:00" in reply.text
    assert [move["label"] for move in reply.moves] == ["13:30", "14:00", "16:00"]
    moved = chronos.move(USER, reply.plan_id, 0, reply.moves[2]["start"])

    assert moved.text == (
        "Готово, внёс в календарь:\n"
        "1. Встреча «Созвон с Петей», ср 11.11 16:00–17:00 (длительность по умолчанию), "
        "напомню за 15 мин"
    )
    entries = chronos.calendars.for_user(USER).entries
    assert [entry["start"] for entry in entries] == [
        "2026-11-11T15:00:00+03:00",
        "2026-11-11T16:00:00+03:00",
    ]
    saved = storage.plan(reply.plan_id)
    assert saved.prediction["items"][0]["start"].startswith("2026-11-11T15:00")
    assert saved.approved_items[0]["start"] == "2026-11-11T16:00:00+03:00"
    assert chronos.move(USER, reply.plan_id, 0, reply.moves[0]["start"]).text == (
        "Этот план уже обработан."
    )


def test_move_rejects_time_that_was_not_offered(storage: Storage) -> None:
    chronos = service(storage, [meeting_submit(TEXT, 1, "15:00", None)])
    chronos.calendars.for_user(USER).entries.append(dict(BUSY_AT_FIFTEEN))
    reply = chronos.handle_message(USER, TEXT)

    rejected = chronos.move(USER, reply.plan_id, 0, "2026-11-11T15:00:00+03:00")

    assert (rejected.text, rejected.plan_id) == (core.SLOT_GONE_TEXT, reply.plan_id)
    assert storage.plan(reply.plan_id).status == "pending"
    assert len(chronos.calendars.for_user(USER).entries) == 1


def test_plan_without_conflict_has_no_move_buttons(storage: Storage) -> None:
    chronos = service(storage, [meeting_submit(TEXT, 1, "15:00", None)])

    reply = chronos.handle_message(USER, TEXT)

    assert reply.moves == []
    assert "свободно" not in reply.text


def test_api_move_route(client: TestClient) -> None:
    headers = {"X-Api-Token": "secret"}
    client.app.state.service.calendars.for_user(USER).entries.append(dict(BUSY_AT_FIFTEEN))
    plan = client.post("/v1/messages", json={"user_id": USER, "text": TEXT}, headers=headers)
    move = plan.json()["moves"][0]

    moved = client.post(
        f"/v1/plans/{plan.json()['plan_id']}/move",
        json={"user_id": USER, "item_index": move["item_index"], "start": move["start"]},
        headers=headers,
    )

    assert moved.json()["text"].startswith("Готово, внёс в календарь:\n1. Встреча")
    assert 'chronos_decisions_total{action="move",kind="status"}' in client.get("/metrics").text


def test_old_database_gets_new_plan_column(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite3"
    old_schema = storage_module.SCHEMA.replace(",\n    approved_items TEXT", "")
    connection = sqlite3.connect(path)
    connection.executescript(old_schema)
    connection.close()

    Storage(path, None)

    columns = {row[1] for row in sqlite3.connect(path).execute("PRAGMA table_info(plans)")}
    assert "approved_items" in columns
