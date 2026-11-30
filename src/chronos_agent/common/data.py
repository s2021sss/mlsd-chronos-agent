"""Загрузка размеченных примеров из data/processed и срезы для оценки."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PROCESSED = ROOT / "data" / "processed"
SOURCES = ("seed", "imitated_user", "synthetic", "synthetic_wave2")

CALENDAR_OPS = {"update", "delete", "complete"}


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def load_examples(split: str | None = None, root: Path = PROCESSED) -> list[dict]:
    """Все примеры с полным эталоном, при необходимости только из одного split."""
    rows = [row for name in SOURCES for row in read_jsonl(root / f"{name}.jsonl")]
    return [row for row in rows if split is None or row["split"] == split]


def is_list(example: dict) -> bool:
    return len(example["items"]) >= 2 or "list" in example["tags"]


def needs_calendar(example: dict) -> bool:
    """Пример, который нельзя решить без чтения календаря: перенос, отмена, отметка задачи
    или уточнение, какое событие менять."""
    return (
        any(item["op"] in CALENDAR_OPS for item in example["items"])
        or bool({"move", "cancel", "ambiguous_target"} & set(example["tags"]))
        or "target" in example["missing"]
    )


# Подмножества test, на которых оценивается каждая конфигурация (раздел 2.3, «Этап 2»).
SCOPES = {
    "all": lambda ex: True,
    "single": lambda ex: not is_list(ex),
    "no_calendar": lambda ex: not needs_calendar(ex),
    "single_no_calendar": lambda ex: not is_list(ex) and not needs_calendar(ex),
}


def select(examples: Iterable[dict], scope: str) -> list[dict]:
    return [ex for ex in examples if SCOPES[scope](ex)]
