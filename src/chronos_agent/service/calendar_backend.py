"""Общий интерфейс календаря пользователя и его реализация в памяти.

Агент календарь только читает: перед каждым сообщением сервис снимает снимок записей в формате
поля `calendar` из `data/README.md`, и агент работает на нём так же, как на офлайн-оценке.
Пишет в календарь только исполнитель после подтверждения (раздел 2.1).

Запись снимка: `{"id", "type": "event" | "task" | "reminder", "title", "start", "end"?,
"status": "free"?, "recurring": true?, "attendees": true?, "foreign": true?}`. `start` и `end`
в ISO 8601 с часовым поясом, у задачи `start` это срок `ГГГГ-ММ-ДД`. `foreign` значит, что
пользователь не организатор события.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol


class CalendarApiError(RuntimeError):
    """Календарь отказал в операции. `status` это HTTP-код, если он есть."""

    def __init__(self, message: str, status: int | None) -> None:
        super().__init__(message)
        self.status = status


class CalendarBackend(Protocol):
    def timezone(self) -> str:
        """Часовой пояс основного календаря, например `Europe/Moscow`."""

    def snapshot(self, now: datetime) -> list[dict]:
        """Записи вокруг `now` в формате снимка (см. докстринг модуля)."""

    def create_event(
        self, event_id: str, title: str, start: datetime, end: datetime, kind: str
    ) -> str:
        """Создаёт событие с заданным id и возвращает его id.

        `kind` это `event` или `reminder`. Напоминание создаётся со статусом «свободен». Если
        событие с таким id уже есть, это не ошибка: так повторное нажатие не плодит дубликаты.
        """

    def move_event(self, event_id: str, start: datetime, end: datetime) -> None: ...

    def delete_event(self, event_id: str) -> None: ...

    def create_task(self, title: str, due: date) -> str: ...

    def move_task(self, task_id: str, due: date) -> None: ...

    def delete_task(self, task_id: str) -> None: ...

    def complete_task(self, task_id: str) -> None: ...


@dataclass
class InMemoryCalendar:
    """Календарь в памяти для тестов, нагрузочного теста и демонстрации без Google."""

    timezone_name: str
    entries: list[dict] = field(default_factory=list)
    _task_numbers: itertools.count = field(default_factory=lambda: itertools.count(1))

    def timezone(self) -> str:
        return self.timezone_name

    def snapshot(self, now: datetime) -> list[dict]:
        return [dict(entry) for entry in self.entries if not entry.get("completed")]

    def _find(self, entry_id: str) -> dict:
        for entry in self.entries:
            if entry["id"] == entry_id:
                return entry
        raise CalendarApiError(f"запись {entry_id} не найдена", status=404)

    def create_event(
        self, event_id: str, title: str, start: datetime, end: datetime, kind: str
    ) -> str:
        if any(entry["id"] == event_id for entry in self.entries):
            return event_id
        entry = {
            "id": event_id,
            "type": kind,
            "title": title,
            "start": start.isoformat(),
            "end": end.isoformat(),
        }
        if kind == "reminder":
            entry["status"] = "free"
        self.entries.append(entry)
        return event_id

    def move_event(self, event_id: str, start: datetime, end: datetime) -> None:
        entry = self._find(event_id)
        entry["start"], entry["end"] = start.isoformat(), end.isoformat()

    def delete_event(self, event_id: str) -> None:
        self.entries.remove(self._find(event_id))

    def create_task(self, title: str, due: date) -> str:
        task_id = f"task{next(self._task_numbers)}"
        self.entries.append(
            {"id": task_id, "type": "task", "title": title, "start": due.isoformat()}
        )
        return task_id

    def move_task(self, task_id: str, due: date) -> None:
        self._find(task_id)["start"] = due.isoformat()

    def delete_task(self, task_id: str) -> None:
        self.entries.remove(self._find(task_id))

    def complete_task(self, task_id: str) -> None:
        self._find(task_id)["completed"] = True
