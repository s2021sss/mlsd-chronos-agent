"""Ответ LLM и его перевод в план (раздел 2.1 и «Этап 2» дизайн-документа).

Модель не считает даты сама. Она описывает дату структурно: сдвиг в днях, день недели или
число, а время пишет как ЧЧ:ММ. Абсолютные моменты, стандартные значения и проверки считает
код. Это разделение языковой интерпретации и детерминированных операций из раздела 2.1.

Формат ответа модели:

    {"outcome": "plan" | "answer" | "clarify" | "unsupported",
     "missing": ["start" | "title" | "target"],
     "answer_window": {"date": DATE, "from": "ЧЧ:ММ" | null, "to": "ЧЧ:ММ" | null},
     "items": [{"op": "create" | "update" | "delete" | "complete",
                "type": "event" | "task" | "reminder",
                "title": str, "date": DATE | null, "time": "ЧЧ:ММ" | null,
                "end_time": "ЧЧ:ММ" | null, "duration_minutes": int | null,
                "in_minutes": int | null, "remind_before_minutes": int | null,
                "timezone": str | null, "target": str | null,
                "shift_minutes": int | null, "span": str}]}

    Для `update`, `delete` и `complete` название и тип берутся из целевой записи календаря.
    При переносе сохраняется длительность исходного события, не указанные дата или время
    остаются прежними, а `shift_minutes` сдвигает событие относительно старого начала.

    DATE = {"relative_days": int} | {"weekday": "mon".."sun", "next_week": bool}
         | {"day": int, "month": int, "year": int | null} | {"end_of_week": true}
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

OUTCOMES = {"plan", "answer", "clarify", "unsupported"}
OPS = {"create", "update", "delete", "complete"}
TYPES = {"event", "task", "reminder"}
WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
DEFAULT_EVENT_MINUTES = 60  # раздел 1.4
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


class PlanError(ValueError):
    """Ответ модели нельзя превратить в план. Текст ошибки уходит модели на исправление."""


def parse_json(content: str | None) -> dict:
    text = (content or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    if not text.startswith("{"):
        match = re.search(r"\{.*\}", text, re.S)
        text = match.group(0) if match else text
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PlanError(f"ответ не является JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise PlanError("ответ должен быть JSON-объектом")
    return data


def resolve_date(spec: dict | None, today: date) -> date | None:
    if not spec:
        return None
    if not isinstance(spec, dict):
        raise PlanError(f"дата должна быть объектом, получено {spec!r}")
    if "relative_days" in spec:
        return today + timedelta(days=int(spec["relative_days"]))
    if "weekday" in spec:
        target = WEEKDAYS.get(str(spec["weekday"]).lower()[:3])
        if target is None:
            raise PlanError(f"неизвестный день недели {spec['weekday']!r}")
        if spec.get("next_week"):
            monday = today - timedelta(days=today.weekday()) + timedelta(days=7)
            return monday + timedelta(days=target)
        return today + timedelta(days=(target - today.weekday()) % 7 or 7)
    if "day" in spec:
        year = spec.get("year") or today.year
        try:
            result = date(int(year), int(spec["month"]), int(spec["day"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise PlanError(f"несуществующая дата {spec!r}") from exc
        if not spec.get("year") and result < today:
            result = result.replace(year=result.year + 1)
        return result
    if spec.get("end_of_week"):
        return today + timedelta(days=6 - today.weekday())
    raise PlanError(f"непонятный формат даты {spec!r}")


def _clock(value: str | None, field: str) -> tuple[int, int] | None:
    if value in (None, ""):
        return None
    match = _TIME.match(str(value).strip())
    if not match:
        raise PlanError(f"{field}: время должно быть в формате ЧЧ:ММ, получено {value!r}")
    return int(match.group(1)), int(match.group(2))


def _zone(name: str | None, default: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or default)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise PlanError(f"неизвестный часовой пояс {name!r}") from exc


def _norm(text: str) -> str:
    text = re.sub(r"[«»\"“”'`]", "", text.lower().replace("ё", "е"))
    return re.sub(r"[\s,.;:!?—–-]+", " ", text).strip()


def to_item(raw: dict, example: dict, now: datetime, calendar: dict[str, dict]) -> dict:
    """Один элемент ответа модели в формате эталона. Ошибки собираются в PlanError."""
    op, kind = raw.get("op", "create"), raw.get("type")
    if op not in OPS:
        raise PlanError(f"op должен быть одним из {sorted(OPS)}, получено {op!r}")
    if kind not in TYPES:
        raise PlanError(f"type должен быть одним из {sorted(TYPES)}, получено {kind!r}")
    title = (raw.get("title") or "").strip()
    span = (raw.get("span") or "").strip()
    if not span or _norm(span) not in _norm(example["text"]):
        raise PlanError(
            f"«{title}»: span должен быть точным фрагментом сообщения, получено {span!r}"
        )
    target = raw.get("target")
    item = {"op": op, "type": kind, "title": title, "start": None, "end": None,
            "remind": None, "target": target, "span": span}  # fmt: skip

    if op in {"update", "delete", "complete"}:
        if target not in calendar:
            raise PlanError(f"«{title}»: target {target!r} не найден в календаре")
        entry = calendar[target]
        item["title"], item["type"] = entry["title"], entry["type"]
        if op == "complete" and entry["type"] != "task":
            raise PlanError("complete применяется только к задачам")
        if op == "update":
            return _moved(raw, item, entry, example, now)
        return item
    if not title:
        raise PlanError("у элемента нет названия: задай уточняющий вопрос")

    tz = _zone(raw.get("timezone"), example["timezone"])
    local_now = now.astimezone(tz)
    day = resolve_date(raw.get("date"), local_now.date())
    start_hm = _clock(raw.get("time"), "time")
    end_hm = _clock(raw.get("end_time"), "end_time")

    if kind == "task":
        if raw.get("in_minutes") and day is None:
            day = (local_now + timedelta(minutes=int(raw["in_minutes"]))).date()
        if day is None:
            raise PlanError(f"«{title}»: у задачи нет даты, нужен уточняющий вопрос")
        item["start"] = day.isoformat()
        return item

    if raw.get("in_minutes"):
        start = local_now + timedelta(minutes=int(raw["in_minutes"]))
        start = start.replace(second=0, microsecond=0)
    else:
        if start_hm is None:
            raise PlanError(f"«{title}»: у {kind} нет времени, нужен уточняющий вопрос")
        day = day or local_now.date()
        start = datetime(day.year, day.month, day.day, *start_hm, tzinfo=tz)
    if start < now - timedelta(minutes=1):
        raise PlanError(f"«{title}»: время {start:%d.%m %H:%M} уже прошло, нужен уточняющий вопрос")
    item["start"] = start.isoformat()

    if kind == "event":
        if end_hm is not None:
            end = start.replace(hour=end_hm[0], minute=end_hm[1])
            if end <= start:
                end += timedelta(days=1)
        else:
            end = start + timedelta(
                minutes=int(raw.get("duration_minutes") or DEFAULT_EVENT_MINUTES)
            )
            if not raw.get("duration_minutes"):
                item["default_duration"] = True
        item["end"] = end.isoformat()
        if raw.get("remind_before_minutes"):
            item["remind"] = (
                start - timedelta(minutes=int(raw["remind_before_minutes"]))
            ).isoformat()
    return item


def _moved(raw: dict, item: dict, entry: dict, example: dict, now: datetime) -> dict:
    """Перенос: новые дата и время поверх старых, длительность исходного события."""
    tz = _zone(raw.get("timezone"), example["timezone"])
    old_start = datetime.fromisoformat(entry["start"]).astimezone(tz)
    old_end = datetime.fromisoformat(entry["end"]).astimezone(tz) if entry.get("end") else None
    if entry["type"] == "task":
        day = resolve_date(raw.get("date"), now.astimezone(tz).date())
        if day is None:
            raise PlanError(f"«{item['title']}»: не указан новый срок задачи")
        item["start"] = day.isoformat()
        return item
    if raw.get("shift_minutes"):
        start = old_start + timedelta(minutes=int(raw["shift_minutes"]))
    else:
        day = resolve_date(raw.get("date"), now.astimezone(tz).date()) or old_start.date()
        hm = _clock(raw.get("time"), "time") or (old_start.hour, old_start.minute)
        if raw.get("date") is None and raw.get("time") is None:
            raise PlanError(f"«{item['title']}»: не указано, на когда переносить")
        start = datetime(day.year, day.month, day.day, *hm, tzinfo=tz)
    if start < now - timedelta(minutes=1):
        raise PlanError(f"«{item['title']}»: новое время {start:%d.%m %H:%M} уже прошло")
    item["start"] = start.isoformat()
    if entry["type"] == "event":
        end_hm = _clock(raw.get("end_time"), "end_time")
        if end_hm is not None:
            item["end"] = start.replace(hour=end_hm[0], minute=end_hm[1]).isoformat()
        else:
            minutes = raw.get("duration_minutes") or (
                (old_end - old_start).total_seconds() / 60 if old_end else DEFAULT_EVENT_MINUTES
            )
            item["end"] = (start + timedelta(minutes=int(minutes))).isoformat()
            if not raw.get("duration_minutes") and not old_end:
                item["default_duration"] = True
    return item


def to_prediction(data: dict, example: dict) -> dict:
    """Весь ответ модели в формате эталона. При ошибках бросает PlanError со списком."""
    outcome = data.get("outcome")
    if outcome not in OUTCOMES:
        raise PlanError(f"outcome должен быть одним из {sorted(OUTCOMES)}, получено {outcome!r}")
    now = datetime.fromisoformat(example["now"])
    pred = {"outcome": outcome, "items": [], "missing": [], "answer_window": None}
    if outcome == "clarify":
        pred["missing"] = [m for m in data.get("missing") or [] if isinstance(m, str)]
    if outcome == "answer":
        pred["answer_window"] = data.get("answer_window")
    if outcome != "plan":
        return pred
    raw_items = data.get("items") or []
    if not raw_items:
        raise PlanError("исход plan, но список items пуст")
    calendar = {str(entry["id"]): entry for entry in example.get("calendar") or []}
    errors, failed_fragments = [], []
    for raw in raw_items:
        try:
            pred["items"].append(to_item(raw, example, now, calendar))
        except PlanError as exc:
            errors.append(str(exc))
            failed_fragments.append(_fragment(raw))
        except (TypeError, ValueError, AttributeError) as exc:
            errors.append(f"ошибка в элементе {raw.get('title')!r}: {exc}")
            failed_fragments.append(_fragment(raw))
    if errors:
        exc = PlanError("; ".join(errors))
        exc.partial = pred  # type: ignore[attr-defined]
        exc.failed_fragments = failed_fragments  # type: ignore[attr-defined]
        raise exc
    return pred


def _fragment(raw: object) -> str:
    """Чем элемент, не прошедший проверку, был в сообщении: `span`, иначе название."""
    if not isinstance(raw, dict):
        return ""
    return str(raw.get("span") or raw.get("title") or "").strip()
