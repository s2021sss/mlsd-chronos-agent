"""Клиент Google: снимок календаря, идемпотентность записи, OAuth. Google подменён MockTransport."""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from service_helpers import NOW, TIMEZONE

from chronos_agent.service.calendar_backend import CalendarApiError
from chronos_agent.service.google_api import (
    SCOPES,
    GoogleAuthExpired,
    GoogleCalendar,
    OAuthClient,
    authorization_url,
    event_id_for,
    refresh_access_token,
)

CLIENT = OAuthClient("client-id", "client-secret", "http://localhost:8000/oauth/callback")

EVENTS = [
    {
        "id": "e1",
        "summary": "Созвон с Петей",
        "start": {"dateTime": "2026-11-11T15:00:00+03:00"},
        "end": {"dateTime": "2026-11-11T16:00:00+03:00"},
        "organizer": {"email": "me@x", "self": True},
    },
    {
        "id": "e2",
        "summary": "Отпуск",
        "start": {"date": "2026-11-20"},
        "end": {"date": "2026-11-22"},
    },
    {
        "id": "e3",
        "summary": "Праздник",
        "transparency": "transparent",
        "start": {"date": "2026-11-12"},
        "end": {"date": "2026-11-13"},
    },
    {
        "id": "e4",
        "summary": "Планёрка",
        "recurringEventId": "series",
        "start": {"dateTime": "2026-11-12T10:00:00+03:00"},
        "end": {"dateTime": "2026-11-12T10:30:00+03:00"},
        "attendees": [{"email": "me@x", "self": True}, {"email": "boss@x"}],
        "organizer": {"email": "boss@x"},
    },
    {
        "id": "e5",
        "summary": "Отклонено",
        "start": {"dateTime": "2026-11-12T12:00:00+03:00"},
        "end": {"dateTime": "2026-11-12T13:00:00+03:00"},
        "attendees": [{"email": "me@x", "self": True, "responseStatus": "declined"}],
    },
    {"id": "e6", "status": "cancelled"},
    {
        "id": "e7",
        "summary": "Купить хлеб",
        "transparency": "transparent",
        "extendedProperties": {"private": {"chronos_kind": "reminder"}},
        "start": {"dateTime": "2026-11-11T18:00:00+03:00"},
        "end": {"dateTime": "2026-11-11T18:15:00+03:00"},
    },
]
TASKS = [
    {"id": "t1", "title": "Сдать отчёт", "due": "2026-11-13T00:00:00.000Z"},
    {"id": "t2", "title": "Без срока"},
]


def google(handler) -> GoogleCalendar:
    return GoogleCalendar(httpx.Client(transport=httpx.MockTransport(handler)), "token", TIMEZONE)


def read_only_handler(request: httpx.Request) -> httpx.Response:
    assert request.headers["Authorization"] == "Bearer token"
    if request.url.path.endswith("/events"):
        return httpx.Response(200, json={"items": EVENTS})
    return httpx.Response(200, json={"items": TASKS})


def test_snapshot_matches_offline_calendar_format() -> None:
    by_id = {entry["id"]: entry for entry in google(read_only_handler).snapshot(NOW)}

    assert set(by_id) == {"e1", "e2", "e3", "e4", "e7", "t1", "t2"}
    assert by_id["e1"] == {
        "id": "e1",
        "type": "event",
        "title": "Созвон с Петей",
        "start": "2026-11-11T15:00:00+03:00",
        "end": "2026-11-11T16:00:00+03:00",
    }
    assert by_id["e2"]["start"] == "2026-11-20T00:00:00+03:00"
    assert by_id["e2"]["end"] == "2026-11-22T00:00:00+03:00"
    assert "status" not in by_id["e2"]
    assert by_id["e3"]["status"] == "free"
    assert by_id["e4"]["recurring"] is True
    assert by_id["e4"]["attendees"] is True
    assert by_id["e4"]["foreign"] is True
    assert by_id["e7"]["type"] == "reminder"
    assert by_id["t1"] == {
        "id": "t1",
        "type": "task",
        "title": "Сдать отчёт",
        "start": "2026-11-13",
    }
    assert by_id["t2"]["start"] == "2026-11-10"


def test_snapshot_follows_pages() -> None:
    pages = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/events"):
            return httpx.Response(200, json={"items": []})
        token = request.url.params.get("pageToken")
        pages.append(token)
        if token is None:
            return httpx.Response(200, json={"items": EVENTS[:1], "nextPageToken": "p2"})
        return httpx.Response(200, json={"items": EVENTS[1:2]})

    ids = [entry["id"] for entry in google(handler).snapshot(NOW)]
    assert pages == [None, "p2"]
    assert ids == ["e1", "e2"]


def test_create_event_is_idempotent_and_silences_google_reminders() -> None:
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        status = 200 if len(bodies) == 1 else 409
        return httpx.Response(status, json={"id": bodies[-1]["id"]})

    calendar = google(handler)
    start = NOW.replace(hour=12)
    end = NOW.replace(hour=13)
    first = calendar.create_event("abc12345", "Созвон", start, end, "event")
    second = calendar.create_event("abc12345", "Созвон", start, end, "event")

    assert first == second == "abc12345"
    assert bodies[0]["reminders"] == {"useDefault": False, "overrides": []}
    assert bodies[0]["transparency"] == "opaque"


def test_reminder_event_is_free_time() -> None:
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={})

    google(handler).create_event("abc12345", "Хлеб", NOW, NOW, "reminder")
    assert bodies[0]["transparency"] == "transparent"
    assert bodies[0]["extendedProperties"]["private"]["chronos_kind"] == "reminder"


def test_move_and_delete_notify_all_guests() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    calendar = google(handler)
    calendar.move_event("e4", NOW.replace(hour=12), NOW.replace(hour=13))
    calendar.delete_event("e4")

    assert [request.method for request in requests] == ["PATCH", "DELETE"]
    assert all(request.url.params["sendUpdates"] == "all" for request in requests)


def test_delete_of_already_deleted_event_is_not_an_error() -> None:
    google(lambda request: httpx.Response(410)).delete_event("gone")


def test_api_errors_carry_status() -> None:
    with pytest.raises(CalendarApiError) as error:
        google(lambda request: httpx.Response(403, text="forbidden")).delete_event("x")
    assert error.value.status == 403
    with pytest.raises(GoogleAuthExpired):
        google(lambda request: httpx.Response(401)).delete_event("x")


def test_task_due_is_sent_as_date() -> None:
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "new"})

    assert google(handler).create_task("Отчёт", NOW.date()) == "new"
    assert bodies[0]["due"] == "2026-11-10T00:00:00.000Z"


def test_event_id_is_valid_for_google_and_stable() -> None:
    event_id = event_id_for("plan", 0)
    assert re.fullmatch(r"[0-9a-v]{5,1024}", event_id)
    assert event_id == event_id_for("plan", 0)
    assert event_id != event_id_for("plan", 1)


def test_authorization_url_requests_offline_access() -> None:
    query = parse_qs(urlparse(authorization_url(CLIENT, "state123")).query)
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]
    assert query["state"] == ["state123"]
    assert query["scope"] == [" ".join(SCOPES)]


def test_revoked_refresh_token_raises_auth_expired() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(GoogleAuthExpired):
        refresh_access_token(http, CLIENT, "old")


def test_client_file_must_contain_redirect_uri(tmp_path) -> None:
    path = tmp_path / "client_secret.json"
    web = {"client_id": "id", "client_secret": "s", "redirect_uris": ["http://other/cb"]}
    path.write_text(json.dumps({"web": web}))
    with pytest.raises(ValueError, match="redirect URI"):
        OAuthClient.from_file(path, CLIENT.redirect_uri)
    path.write_text(json.dumps({"installed": web}))
    with pytest.raises(ValueError, match="Web application"):
        OAuthClient.from_file(path, CLIENT.redirect_uri)
