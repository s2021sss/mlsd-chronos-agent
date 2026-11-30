"""Общие части промптов одного вызова и агента: правила и сообщение пользователя."""

from __future__ import annotations

from datetime import datetime
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

RULES = Path(__file__).resolve().parent / "prompts" / "rules.md"
WEEKDAY_NAMES = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]


@cache
def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def system_prompt(own: Path) -> str:
    """Общие правила разбора (разделы 1.4 и 2.1) и часть конкретной конфигурации."""
    return read(RULES) + "\n" + read(own)


def user_header(example: dict) -> str:
    now = datetime.fromisoformat(example["now"]).astimezone(ZoneInfo(example["timezone"]))
    return (
        f"Сейчас: {now:%Y-%m-%d %H:%M}, {WEEKDAY_NAMES[now.weekday()]}. "
        f"Часовой пояс пользователя: {example['timezone']}."
    )


def user_message(example: dict) -> str:
    return f"{user_header(example)}\nСообщение пользователя:\n{example['text']}"
