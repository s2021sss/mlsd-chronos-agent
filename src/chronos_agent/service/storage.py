"""SQLite-хранилище сервиса: пользователи, планы, выполненные элементы, напоминания.

Вместе с каждым сообщением сохраняются момент отправки и снимок календаря, который видел
агент (раздел 3.3, шаг 5): по ним сообщения пилота можно разобрать другой моделью. Токены
Google хранятся зашифрованными ключом `CHRONOS_TOKEN_KEY`, остальные поля открытым текстом.

Статусы плана: `pending` ждёт решения, `executing` выполняется, `done` выполнен, `failed`
выполнен с ошибками, `cancelled` пользователь отменил кнопкой, `superseded` план закрыт новым
сообщением без решения, `edited` пользователь попросил исправить, `closed` исход не план
(вопрос, ответ, «не умею»). У плана, построенного после «Изменить», в `previous_plan_id` id
исправленного плана: по этой паре считаются исправленные элементы (раздел 2.1).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from cryptography.fernet import Fernet

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    timezone TEXT,
    refresh_token BLOB,
    access_token BLOB,
    access_expires_at REAL,
    pending_context TEXT,
    pending_plan_id TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_states (
    state TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS plans (
    plan_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    received_at TEXT NOT NULL,
    text TEXT NOT NULL,
    timezone TEXT NOT NULL,
    calendar_snapshot TEXT NOT NULL,
    prediction TEXT NOT NULL,
    outcome TEXT NOT NULL,
    status TEXT NOT NULL,
    latency_seconds REAL NOT NULL,
    llm_steps INTEGER NOT NULL,
    prompt_tokens INTEGER NOT NULL,
    completion_tokens INTEGER NOT NULL,
    decided_at TEXT,
    approved_items TEXT,
    previous_plan_id TEXT
);
CREATE INDEX IF NOT EXISTS plans_by_user ON plans (user_id, received_at);
CREATE TABLE IF NOT EXISTS executed_items (
    plan_id TEXT NOT NULL,
    item_index INTEGER NOT NULL,
    status TEXT NOT NULL,
    external_id TEXT,
    error TEXT,
    PRIMARY KEY (plan_id, item_index)
);
CREATE TABLE IF NOT EXISTS reminders (
    reminder_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    event_id TEXT,
    text TEXT NOT NULL,
    remind_at TEXT NOT NULL,
    sent_at TEXT
);
CREATE INDEX IF NOT EXISTS reminders_due ON reminders (sent_at, remind_at);
"""
OAUTH_STATE_TTL_SECONDS = 15 * 60
# Колонки, добавленные после первого запуска: в базе на томе их создаёт ALTER TABLE.
ADDED_PLAN_COLUMNS = {"approved_items": "TEXT", "previous_plan_id": "TEXT"}
ADDED_USER_COLUMNS = {"pending_plan_id": "TEXT"}


def utc_now_text() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class GoogleTokens:
    refresh_token: str
    access_token: str | None
    access_expires_at: float | None


@dataclass(frozen=True)
class PlanRecord:
    plan_id: str
    user_id: int
    text: str
    timezone: str
    received_at: str
    calendar_snapshot: list[dict]
    prediction: dict
    outcome: str
    status: str
    # Элементы для исполнителя, если они отличаются от ответа модели: пользователь перенёс
    # встречу кнопкой «Перенести на …» или бот убрал встречи, где пользователь не организатор.
    # Ответ модели в `prediction` не меняется: по нему считаются офлайн-метрики.
    approved_items: list[dict] | None
    # План, который пользователь исправлял кнопкой «Изменить», если этот план его исправление.
    previous_plan_id: str | None

    @property
    def items(self) -> list[dict]:
        """Элементы, которые исполнитель запишет в календарь."""
        if self.approved_items is not None:
            return self.approved_items
        return self.prediction["items"]


class Storage:
    """Потокобезопасная обёртка над одним соединением SQLite в режиме WAL."""

    def __init__(self, path: Path, token_key: str | None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.executescript(SCHEMA)
        for table, added_columns in (("plans", ADDED_PLAN_COLUMNS), ("users", ADDED_USER_COLUMNS)):
            existing = {row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")}
            for column, column_type in added_columns.items():
                if column not in existing:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")
        self._lock = threading.Lock()
        self._cipher = Fernet(token_key.encode()) if token_key else None

    def _execute(self, sql: str, params: tuple) -> int:
        """Запрос на изменение. Возвращает число затронутых строк."""
        with self._lock:
            return self._db.execute(sql, params).rowcount

    def _fetch(self, sql: str, params: tuple) -> list[sqlite3.Row]:
        # Соединение общее для всех потоков, поэтому строки читаются под той же блокировкой,
        # что и запрос: иначе курсор успевает перезаписать запрос другого потока.
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    def _fetch_one(self, sql: str, params: tuple) -> sqlite3.Row | None:
        rows = self._fetch(sql, params)
        return rows[0] if rows else None

    def _encrypt(self, value: str | None) -> bytes | None:
        if value is None:
            return None
        if self._cipher is None:
            raise RuntimeError("не задан CHRONOS_TOKEN_KEY, токены Google хранить нельзя")
        return self._cipher.encrypt(value.encode())

    def _decrypt(self, value: bytes | None) -> str | None:
        if value is None:
            return None
        if self._cipher is None:
            raise RuntimeError("не задан CHRONOS_TOKEN_KEY, токены Google прочитать нельзя")
        return self._cipher.decrypt(value).decode()

    # --- пользователи и OAuth ---

    def ensure_user(self, user_id: int) -> None:
        self._execute(
            "INSERT OR IGNORE INTO users (user_id, created_at) VALUES (?, ?)",
            (user_id, utc_now_text()),
        )

    def user_timezone(self, user_id: int) -> str | None:
        row = self._fetch_one("SELECT timezone FROM users WHERE user_id = ?", (user_id,))
        return row["timezone"] if row else None

    def set_timezone(self, user_id: int, timezone: str) -> None:
        self.ensure_user(user_id)
        self._execute("UPDATE users SET timezone = ? WHERE user_id = ?", (timezone, user_id))

    def save_oauth_state(self, state: str, user_id: int) -> None:
        self._execute(
            "INSERT INTO oauth_states (state, user_id, created_at) VALUES (?, ?, ?)",
            (state, user_id, time.time()),
        )

    def pop_oauth_state(self, state: str) -> int | None:
        """Одноразовый state: возвращает пользователя, если state выдан не позже 15 минут назад."""
        with self._lock:
            row = self._db.execute(
                "DELETE FROM oauth_states WHERE state = ? RETURNING user_id, created_at", (state,)
            ).fetchone()
        if row is None or time.time() - row["created_at"] > OAUTH_STATE_TTL_SECONDS:
            return None
        return row["user_id"]

    def save_tokens(self, user_id: int, tokens: GoogleTokens) -> None:
        self.ensure_user(user_id)
        self._execute(
            "UPDATE users SET refresh_token = ?, access_token = ?, access_expires_at = ? "
            "WHERE user_id = ?",
            (
                self._encrypt(tokens.refresh_token),
                self._encrypt(tokens.access_token),
                tokens.access_expires_at,
                user_id,
            ),
        )

    def tokens(self, user_id: int) -> GoogleTokens | None:
        row = self._fetch_one(
            "SELECT refresh_token, access_token, access_expires_at FROM users WHERE user_id = ?",
            (user_id,),
        )
        if row is None or row["refresh_token"] is None:
            return None
        return GoogleTokens(
            refresh_token=self._decrypt(row["refresh_token"]),
            access_token=self._decrypt(row["access_token"]),
            access_expires_at=row["access_expires_at"],
        )

    def forget_tokens(self, user_id: int) -> None:
        self._execute(
            "UPDATE users SET refresh_token = NULL, access_token = NULL, access_expires_at = NULL "
            "WHERE user_id = ?",
            (user_id,),
        )

    def set_pending_context(self, user_id: int, context: str | None) -> None:
        self.ensure_user(user_id)
        self._execute("UPDATE users SET pending_context = ? WHERE user_id = ?", (context, user_id))

    def set_pending_edit(self, user_id: int, plan_id: str) -> None:
        """Запоминает план, который пользователь исправляет кнопкой «Изменить»."""
        self.ensure_user(user_id)
        self._execute("UPDATE users SET pending_plan_id = ? WHERE user_id = ?", (plan_id, user_id))

    def pop_pending_context(self, user_id: int) -> tuple[str | None, str | None]:
        """Контекст для склейки со следующим сообщением и исправляемый план, оба сбрасываются.

        Returns:
            Пара `(контекст, id исправляемого плана)`, любой из элементов может быть None.
        """
        with self._lock:
            row = self._db.execute(
                "SELECT pending_context, pending_plan_id FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            self._db.execute(
                "UPDATE users SET pending_context = NULL, pending_plan_id = NULL WHERE user_id = ?",
                (user_id,),
            )
        if row is None:
            return None, None
        return row["pending_context"], row["pending_plan_id"]

    # --- планы ---

    def save_plan(
        self,
        plan: PlanRecord,
        latency_seconds: float,
        trace: dict,
    ) -> None:
        self._execute(
            "INSERT INTO plans (plan_id, user_id, received_at, text, timezone, calendar_snapshot,"
            " prediction, outcome, status, latency_seconds, llm_steps, prompt_tokens,"
            " completion_tokens, approved_items, previous_plan_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                plan.plan_id,
                plan.user_id,
                plan.received_at,
                plan.text,
                plan.timezone,
                json.dumps(plan.calendar_snapshot, ensure_ascii=False),
                json.dumps(plan.prediction, ensure_ascii=False),
                plan.outcome,
                plan.status,
                latency_seconds,
                trace.get("steps", 0),
                trace.get("prompt_tokens", 0),
                trace.get("completion_tokens", 0),
                None
                if plan.approved_items is None
                else json.dumps(plan.approved_items, ensure_ascii=False),
                plan.previous_plan_id,
            ),
        )

    def plan(self, plan_id: str) -> PlanRecord | None:
        row = self._fetch_one("SELECT * FROM plans WHERE plan_id = ?", (plan_id,))
        if row is None:
            return None
        return _plan_from_row(row)

    def plans_since(self, since: datetime) -> list[PlanRecord]:
        """Все записи `plans`, полученные не раньше `since`, в порядке получения."""
        rows = self._fetch(
            "SELECT * FROM plans WHERE received_at >= ? ORDER BY received_at",
            (since.astimezone(UTC).isoformat(timespec="seconds"),),
        )
        return [_plan_from_row(row) for row in rows]

    def plan_costs_since(self, since: datetime) -> list[sqlite3.Row]:
        """Исход, задержка, шаги агента и токены каждого сообщения с `since` для сводки пилота."""
        return self._fetch(
            "SELECT outcome, latency_seconds, llm_steps, prompt_tokens, completion_tokens "
            "FROM plans WHERE received_at >= ?",
            (since.astimezone(UTC).isoformat(timespec="seconds"),),
        )

    def approve_items(self, plan_id: str, items: list[dict]) -> bool:
        """Сохраняет изменённые пользователем элементы плана, пока план ждёт решения.

        Returns:
            False, если план уже подтверждён, отменён или закрыт новым сообщением.
        """
        changed = self._execute(
            "UPDATE plans SET approved_items = ? WHERE plan_id = ? AND status = 'pending'",
            (json.dumps(items, ensure_ascii=False), plan_id),
        )
        return changed == 1

    def messages_since(self, user_id: int, since: datetime) -> int:
        row = self._fetch_one(
            "SELECT COUNT(*) AS messages FROM plans WHERE user_id = ? AND received_at >= ?",
            (user_id, since.astimezone(UTC).isoformat(timespec="seconds")),
        )
        return row["messages"]

    def switch_plan_status(self, plan_id: str, allowed_from: tuple[str, ...], new: str) -> bool:
        """Атомарно меняет статус, только если текущий входит в `allowed_from`.

        Так повторное нажатие «Подтвердить» не запускает исполнитель второй раз.
        """
        placeholders = ", ".join("?" for _ in allowed_from)
        changed = self._execute(
            f"UPDATE plans SET status = ?, decided_at = ? "
            f"WHERE plan_id = ? AND status IN ({placeholders})",
            (new, utc_now_text(), plan_id, *allowed_from),
        )
        return changed == 1

    def close_pending_plans(self, user_id: int) -> None:
        """Новое сообщение закрывает неподтверждённые планы: кнопки старого плана больше не
        действуют, иначе можно подтвердить план, построенный по устаревшему календарю.

        Статус `superseded`, а не `cancelled`: пользователь план не отменял, а просто не ответил
        на него, и в cancel rate такой план не входит (раздел 2.1)."""
        self._execute(
            "UPDATE plans SET status = 'superseded', decided_at = ? "
            "WHERE user_id = ? AND status = 'pending'",
            (utc_now_text(), user_id),
        )

    # --- выполнение ---

    def item_status(self, plan_id: str, item_index: int) -> str | None:
        row = self._fetch_one(
            "SELECT status FROM executed_items WHERE plan_id = ? AND item_index = ?",
            (plan_id, item_index),
        )
        return row["status"] if row else None

    def record_item(
        self,
        plan_id: str,
        item_index: int,
        status: str,
        external_id: str | None,
        error: str | None,
    ) -> None:
        self._execute(
            "INSERT OR REPLACE INTO executed_items (plan_id, item_index, status, external_id,"
            " error) VALUES (?, ?, ?, ?, ?)",
            (plan_id, item_index, status, external_id, error),
        )

    # --- напоминания ---

    def add_reminder(self, user_id: int, event_id: str | None, text: str, at: datetime) -> None:
        self._execute(
            "INSERT INTO reminders (user_id, event_id, text, remind_at) VALUES (?, ?, ?, ?)",
            (user_id, event_id, text, at.astimezone(UTC).isoformat(timespec="seconds")),
        )

    def event_reminders(self, user_id: int, event_id: str) -> list[sqlite3.Row]:
        return self._fetch(
            "SELECT reminder_id, remind_at FROM reminders "
            "WHERE user_id = ? AND event_id = ? AND sent_at IS NULL",
            (user_id, event_id),
        )

    def move_reminder(self, reminder_id: int, at: datetime) -> None:
        self._execute(
            "UPDATE reminders SET remind_at = ? WHERE reminder_id = ?",
            (at.astimezone(UTC).isoformat(timespec="seconds"), reminder_id),
        )

    def drop_event_reminders(self, user_id: int, event_id: str) -> None:
        self._execute(
            "DELETE FROM reminders WHERE user_id = ? AND event_id = ? AND sent_at IS NULL",
            (user_id, event_id),
        )

    def claim_due_reminders(self, now: datetime) -> list[dict]:
        """Наступившие напоминания помечаются отправленными в той же транзакции."""
        moment = now.astimezone(UTC).isoformat(timespec="seconds")
        with self._lock:
            rows = self._db.execute(
                "UPDATE reminders SET sent_at = ? WHERE sent_at IS NULL AND remind_at <= ? "
                "RETURNING reminder_id, user_id, text, remind_at",
                (utc_now_text(), moment),
            ).fetchall()
        return [dict(row) for row in rows]


def _plan_from_row(row: sqlite3.Row) -> PlanRecord:
    """Запись таблицы `plans` в виде `PlanRecord`."""
    return PlanRecord(
        plan_id=row["plan_id"],
        user_id=row["user_id"],
        text=row["text"],
        timezone=row["timezone"],
        received_at=row["received_at"],
        calendar_snapshot=json.loads(row["calendar_snapshot"]),
        prediction=json.loads(row["prediction"]),
        outcome=row["outcome"],
        status=row["status"],
        approved_items=None if row["approved_items"] is None else json.loads(row["approved_items"]),
        previous_plan_id=row["previous_plan_id"],
    )
