"""OAuth Google и календарь поверх REST API Google Calendar и Google Tasks.

Запросы идут через переданный `httpx.Client`, поэтому в тестах Google подменяется
`httpx.MockTransport`. Приложение OAuth работает в тестовом режиме (раздел 3.3): refresh-токен
живёт семь дней, после этого Google отвечает `invalid_grant`, и бот просит войти заново.
"""

from __future__ import annotations

import json
import time
from base64 import b32hexencode
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from chronos_agent.service.calendar_backend import CalendarApiError

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CALENDAR_API = "https://www.googleapis.com/calendar/v3/calendars/primary"
TASKS_API = "https://tasks.googleapis.com/tasks/v1/lists/@default/tasks"
SCOPES = (
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/tasks",
)
# Окно снимка: агент ищет записи на 30 дней вперёд, а перенос может касаться и прошедшей недели.
SNAPSHOT_DAYS_BEFORE = 7
SNAPSHOT_DAYS_AFTER = 60
MAX_EVENT_PAGES = 4
REMINDER_EVENT_MINUTES = 15
PRIVATE_KIND_KEY = "chronos_kind"
# По умолчанию Google шлёт уведомление об изменении только гостям вне Google Calendar
# (`externalOnly`). Бот обещает, что участники узнают о переносе и отмене (раздел 1.4).
NOTIFY_ALL_GUESTS = {"sendUpdates": "all"}


class GoogleAuthExpired(RuntimeError):
    """Refresh-токен отозван или истёк: пользователю нужно снова пройти OAuth."""


@dataclass(frozen=True)
class OAuthClient:
    client_id: str
    client_secret: str
    redirect_uri: str

    @classmethod
    def from_file(cls, path: Path, redirect_uri: str) -> OAuthClient:
        """Читает `client_secret.json`, скачанный из Google Cloud для клиента Web application."""
        data = json.loads(path.read_text(encoding="utf-8"))
        if "web" not in data:
            raise ValueError(f"{path}: нужен OAuth-клиент типа Web application (ключ 'web')")
        web = data["web"]
        if redirect_uri not in web.get("redirect_uris", []):
            raise ValueError(f"{path}: redirect URI {redirect_uri} не добавлен в клиент Google")
        return cls(web["client_id"], web["client_secret"], redirect_uri)


@dataclass(frozen=True)
class TokenGrant:
    access_token: str
    expires_at: float
    refresh_token: str | None


def authorization_url(client: OAuthClient, state: str) -> str:
    query = {
        "client_id": client.client_id,
        "redirect_uri": client.redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{AUTH_URL}?{urlencode(query)}"


def _token_request(http: httpx.Client, form: dict) -> TokenGrant:
    response = http.post(TOKEN_URL, data=form)
    if response.status_code == 400 and response.json().get("error") == "invalid_grant":
        raise GoogleAuthExpired("Google отозвал доступ, нужно войти заново")
    if response.status_code != 200:
        raise CalendarApiError(
            f"OAuth: {response.status_code} {response.text}", response.status_code
        )
    payload = response.json()
    return TokenGrant(
        access_token=payload["access_token"],
        expires_at=time.time() + int(payload["expires_in"]),
        refresh_token=payload.get("refresh_token"),
    )


def exchange_code(http: httpx.Client, client: OAuthClient, code: str) -> TokenGrant:
    grant = _token_request(
        http,
        {
            "code": code,
            "client_id": client.client_id,
            "client_secret": client.client_secret,
            "redirect_uri": client.redirect_uri,
            "grant_type": "authorization_code",
        },
    )
    if grant.refresh_token is None:
        raise CalendarApiError("Google не выдал refresh-токен", status=None)
    return grant


def refresh_access_token(http: httpx.Client, client: OAuthClient, refresh_token: str) -> TokenGrant:
    return _token_request(
        http,
        {
            "refresh_token": refresh_token,
            "client_id": client.client_id,
            "client_secret": client.client_secret,
            "grant_type": "refresh_token",
        },
    )


def event_id_for(plan_id: str, item_index: int) -> str:
    """Детерминированный id события Google: base32hex, только символы 0-9 и a-v.

    Повторная вставка с тем же id даёт 409, и исполнитель считает элемент выполненным.
    """
    digest = sha256(f"{plan_id}:{item_index}".encode()).digest()
    return b32hexencode(digest).decode().rstrip("=").lower()


def _task_due(due: date) -> str:
    return f"{due.isoformat()}T00:00:00.000Z"


class GoogleCalendar:
    """Основной календарь и список задач по умолчанию одного пользователя."""

    def __init__(self, http: httpx.Client, access_token: str, timezone_name: str) -> None:
        self.http = http
        self.headers = {"Authorization": f"Bearer {access_token}"}
        self.timezone_name = timezone_name

    def _call(self, method: str, url: str, params: dict | None, body: dict | None) -> dict:
        response = self.http.request(method, url, params=params, json=body, headers=self.headers)
        if response.status_code == 401:
            raise GoogleAuthExpired("access-токен не принят")
        if response.status_code >= 400:
            raise CalendarApiError(
                f"{method} {url}: {response.status_code} {response.text[:300]}",
                response.status_code,
            )
        return response.json() if response.content else {}

    def timezone(self) -> str:
        return self.timezone_name

    @staticmethod
    def fetch_timezone(http: httpx.Client, access_token: str) -> str:
        response = http.get(CALENDAR_API, headers={"Authorization": f"Bearer {access_token}"})
        if response.status_code != 200:
            raise CalendarApiError(
                f"настройки календаря: {response.status_code}", response.status_code
            )
        return response.json()["timeZone"]

    def snapshot(self, now: datetime) -> list[dict]:
        return self._events(now) + self._tasks(now)

    def _events(self, now: datetime) -> list[dict]:
        zone = ZoneInfo(self.timezone_name)
        params = {
            "timeMin": (now - timedelta(days=SNAPSHOT_DAYS_BEFORE)).isoformat(),
            "timeMax": (now + timedelta(days=SNAPSHOT_DAYS_AFTER)).isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": 250,
        }
        entries = []
        for _ in range(MAX_EVENT_PAGES):
            page = self._call("GET", f"{CALENDAR_API}/events", params, None)
            for event in page.get("items", []):
                entry = _event_entry(event, zone)
                if entry is not None:
                    entries.append(entry)
            if "nextPageToken" not in page:
                break
            params = {**params, "pageToken": page["nextPageToken"]}
        return entries

    def _tasks(self, now: datetime) -> list[dict]:
        page = self._call("GET", TASKS_API, {"showCompleted": "false", "maxResults": 100}, None)
        today = now.astimezone(ZoneInfo(self.timezone_name)).date().isoformat()
        return [
            {
                "id": task["id"],
                "type": "task",
                "title": task.get("title", ""),
                "start": task["due"][:10] if task.get("due") else today,
            }
            for task in page.get("items", [])
            if task.get("status") != "completed"
        ]

    def create_event(
        self, event_id: str, title: str, start: datetime, end: datetime, kind: str
    ) -> str:
        body = {
            "id": event_id,
            "summary": title,
            "start": {"dateTime": start.isoformat(), "timeZone": self.timezone_name},
            "end": {"dateTime": end.isoformat(), "timeZone": self.timezone_name},
            "reminders": {"useDefault": False, "overrides": []},
            "transparency": "transparent" if kind == "reminder" else "opaque",
            "extendedProperties": {"private": {PRIVATE_KIND_KEY: kind}},
        }
        try:
            self._call("POST", f"{CALENDAR_API}/events", None, body)
        except CalendarApiError as exc:
            if exc.status != 409:
                raise
        return event_id

    def move_event(self, event_id: str, start: datetime, end: datetime) -> None:
        self._call(
            "PATCH",
            f"{CALENDAR_API}/events/{event_id}",
            NOTIFY_ALL_GUESTS,
            {
                "start": {"dateTime": start.isoformat(), "timeZone": self.timezone_name},
                "end": {"dateTime": end.isoformat(), "timeZone": self.timezone_name},
            },
        )

    def delete_event(self, event_id: str) -> None:
        try:
            self._call("DELETE", f"{CALENDAR_API}/events/{event_id}", NOTIFY_ALL_GUESTS, None)
        except CalendarApiError as exc:
            if exc.status != 410:
                raise

    def create_task(self, title: str, due: date) -> str:
        task = self._call("POST", TASKS_API, None, {"title": title, "due": _task_due(due)})
        return task["id"]

    def move_task(self, task_id: str, due: date) -> None:
        self._call("PATCH", f"{TASKS_API}/{task_id}", None, {"due": _task_due(due)})

    def delete_task(self, task_id: str) -> None:
        self._call("DELETE", f"{TASKS_API}/{task_id}", None, None)

    def complete_task(self, task_id: str) -> None:
        self._call("PATCH", f"{TASKS_API}/{task_id}", None, {"status": "completed"})


def _event_entry(event: dict, zone: ZoneInfo) -> dict | None:
    """Событие Google в формате снимка. Отменённые и отклонённые события пропускаются.

    `foreign: true` ставится, если организатор события не владелец календаря: такие встречи
    бот не переносит и не удаляет (раздел 1.3).
    """
    if event.get("status") == "cancelled":
        return None
    attendees = event.get("attendees") or []
    if any(a.get("self") and a.get("responseStatus") == "declined" for a in attendees):
        return None
    start, end = event.get("start", {}), event.get("end", {})
    if "dateTime" in start:
        start_text, end_text = start["dateTime"], end.get("dateTime")
    else:
        day = date.fromisoformat(start["date"])
        last = date.fromisoformat(end["date"]) if "date" in end else day + timedelta(days=1)
        start_text = datetime(day.year, day.month, day.day, tzinfo=zone).isoformat()
        end_text = datetime(last.year, last.month, last.day, tzinfo=zone).isoformat()
    kind = (event.get("extendedProperties", {}).get("private", {})).get(PRIVATE_KIND_KEY)
    entry = {
        "id": event["id"],
        "type": "reminder" if kind == "reminder" else "event",
        "title": event.get("summary", ""),
        "start": start_text,
        "end": end_text,
    }
    if event.get("transparency") == "transparent":
        entry["status"] = "free"
    if event.get("recurringEventId"):
        entry["recurring"] = True
    if any(not a.get("self") for a in attendees):
        entry["attendees"] = True
    organizer = event.get("organizer")
    if organizer is not None and not organizer.get("self", False):
        entry["foreign"] = True
    return entry
