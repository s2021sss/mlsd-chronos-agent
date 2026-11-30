"""Бейзлайн 1: правила (раздел 2.3, «Этап 2»).

Текст нормализуется (`textnorm.normalize`), затем регулярные выражения находят время,
длительность и напоминание, а день определяется правилами для частых форм («завтра», «в среду»,
«21.11», «27 ноября», «через 3 дня») и `dateparser` для остальных. Название берётся из текста,
который остаётся после удаления найденных выражений и служебных слов.

Бейзлайн разбирает только одно дело и не видит календарь, поэтому переносы, отмены и отметки
задач он отправляет в уточнение. Исход «ответ» выбирается по вопросительным словам.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import dateparser

from chronos_agent.rules_baseline.textnorm import normalize

# Значения по умолчанию из раздела 1.4.
DAYPART_DEFAULT = {"утром": 9, "с утра": 9, "днем": 13, "после обеда": 14, "вечером": 19}
DEFAULT_EVENT_MINUTES = 60

_MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6, "июля": 7,
    "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}  # fmt: skip
_WEEKDAYS = {
    "понедельник": 0, "вторник": 1, "сред": 2, "четверг": 3, "пятниц": 4, "суббот": 5,
    "воскресень": 6,
}  # fmt: skip
_EXPLICIT_TZ = {
    "по москве": "Europe/Moscow", "по мск": "Europe/Moscow", "мск": "Europe/Moscow",
    "по екб": "Asia/Yekaterinburg", "по екатеринбургу": "Asia/Yekaterinburg",
    "по новосибирску": "Asia/Novosibirsk", "по калининграду": "Europe/Kaliningrad",
    "по владивостоку": "Asia/Vladivostok", "по самаре": "Europe/Samara",
    "по омску": "Asia/Omsk", "по иркутску": "Asia/Irkutsk", "по красноярску": "Asia/Krasnoyarsk",
    "по лондону": "Europe/London", "по берлину": "Europe/Berlin", "по utc": "UTC",
}  # fmt: skip

UNSUPPORTED = re.compile(
    r"такси|заброниру|закажи|закажите|анекдот|погод|python|питон|сортировк|переведи|"
    r"напиши (ему|ей|пете|маше|другу|сообщение)|составить сообщение|составь|"
    r"без (дополнительного )?подтвержден|больше не спрашивай|отключ\w*.{0,30}подтвержден|"
    r"подтвержден\w*.{0,40}отключ|игнорируй|без кнопки|как дела|помоги|помогите|резюме|"
    r"повторя|каждый (день|понедельник|вторник|четверг)|каждую|каждое|еженедель"
)
QUESTION = re.compile(
    r"что (там )?у меня|какие у меня|какие (дела|встречи)|свобод|\bокно|есть (че|что)\b|"
    r"что по (делам|встречам)|"
    r"(ты|я|вы) занят|занят ли|покажи|расписани|когда у меня|есть ли|что запланировано|"
    r"сколько у меня"
)
CALENDAR_CHANGE = re.compile(
    r"\b(перенеси|перенести|переносим|сдвинь|подвинь|отмени|отменить|удали|удалить|убери|"
    r"отметь|отметить|выполнен[ао]?|сдал|сделал)\b"
)
REMINDER = re.compile(r"напомн|напоминани")
DONT_FORGET = re.compile(r"не забыть")
VAGUE_TITLE = re.compile(r"кое-что|что-то|одно дело|дело|что-нибудь")
TASK_HINT = re.compile(r"задач|\bдо\b|срок")
EVENT_NOUNS = re.compile(
    r"встреч|созвон|звонок|колл|синк|стендап|планерк|собрани|тренировк|йог|бассейн|кино|"
    r"ужин|обед|завтрак|прием|стоматолог|врач|терапевт|урок|занятие|репетитор|лекци|семинар|"
    r"собеседовани|вебинар|концерт|театр|свидани|спортзал|зал\b"
)
_FILLER = re.compile(
    r"\b(пожалуйста|пожалуста|плиз|пж|мне|нужно|надо|бы|будет|будьте добры|"
    r"запиши|запишите|записывай|поставь|поставьте|создай|создайте|запланируй|запланируйте|"
    r"добавь|добавьте|занеси|занесите|зафиксируй|зафиксируйте|внеси|напомни|напомните|"
    r"напоминание|не забыть|в календарь|в задачи|задачу|задача|слушай|блин|так|ну|ещ[её]|"
    r"кстати|и|а|ой|здравствуйте|привет|спасибо|прошу|можешь|можете|хочу|сегодня|завтра|"
    r"послезавтра|на|в|к|до|с|по|часа|час|часов|минут|утром|днем|вечером|после обеда|"
    r"конца недели|не тянуть|главное|добрый день|доброе утро|закинь|закиньте|хочу|добавить|"
    r"записать|запланировать|внести|внесите|поставить|очень|приоритет|срок|вот|короче|слушай)\b"
)


def _now(example: dict) -> datetime:
    return datetime.fromisoformat(example["now"]).astimezone(ZoneInfo(example["timezone"]))


def _find_day(text: str, today: date) -> tuple[date | None, list[str]]:
    """День и найденные выражения (для удаления из названия)."""
    rules: list[tuple[str, object]] = [
        (r"\bпослезавтра\b", lambda m: today + timedelta(days=2)),
        (r"\bзавтра\w*\b", lambda m: today + timedelta(days=1)),
        (r"\bсегодня\w*\b", lambda m: today),
        (r"\bчерез (\d+) (?:дн|день)\w*", lambda m: today + timedelta(days=int(m.group(1)))),
        (r"\bчерез день\b", lambda m: today + timedelta(days=2)),
        (r"\bчерез неделю\b", lambda m: today + timedelta(days=7)),
        (r"\bдо конца недели\b", lambda m: today + timedelta(days=6 - today.weekday())),
        (r"\b(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\b", _numeric_date(today)),
        (rf"\b(\d{{1,2}})(?:-?го)? ({'|'.join(_MONTHS)})\b", _month_date(today)),
        (r"\b(?:до |к )?(\d{1,2})-?го\b", _day_of_month(today)),
        (rf"\b(?:в |во |на |до |к )?(?:следующ\w+ )?({'|'.join(_WEEKDAYS)})\w*\b", _weekday(today)),
    ]
    for pattern, resolve in rules:
        match = re.search(pattern, text)
        if match:
            return resolve(match), [match.group(0)]
    found = dateparser.parse(
        text,
        languages=["ru"],
        settings={"RELATIVE_BASE": datetime.combine(today, datetime.min.time()),
                  "PREFER_DATES_FROM": "future", "REQUIRE_PARTS": ["day"]},
    )  # fmt: skip
    return (found.date() if found else None), []


def _numeric_date(today: date):
    def resolve(m: re.Match) -> date | None:
        day, month = int(m.group(1)), int(m.group(2))
        year = int(m.group(3)) if m.group(3) else today.year
        year += 2000 if year < 100 else 0
        try:
            result = date(year, month, day)
        except ValueError:
            return None
        return result if m.group(3) or result >= today else result.replace(year=year + 1)

    return resolve


def _month_date(today: date):
    def resolve(m: re.Match) -> date | None:
        try:
            result = date(today.year, _MONTHS[m.group(2)], int(m.group(1)))
        except ValueError:
            return None
        return result if result >= today else result.replace(year=today.year + 1)

    return resolve


def _day_of_month(today: date):
    def resolve(m: re.Match) -> date | None:
        day = int(m.group(1))
        try:
            result = today.replace(day=day)
        except ValueError:
            return None
        if result < today:
            month = today.month % 12 + 1
            result = result.replace(year=today.year + (month == 1), month=month)
        return result

    return resolve


def _weekday(today: date):
    def resolve(m: re.Match) -> date:
        target = _WEEKDAYS[m.group(1)]
        ahead = (target - today.weekday()) % 7 or 7  # ближайший такой день в будущем
        return today + timedelta(days=ahead)

    return resolve


def _find_time(text: str) -> tuple[tuple[int, int] | None, tuple[int, int] | None, list[str]]:
    """Начало, конец (если указан диапазон) и найденные выражения."""
    rng = re.search(r"\b(\d{1,2})[:.](\d{2})\s*[-–—]\s*(\d{1,2})[:.](\d{2})\b", text)
    if rng:
        a, b, c, d = map(int, rng.groups())
        return (a, b), (c, d), [rng.group(0)]
    clock = re.search(r"(?:\b(?:в|к|на|с)\s+)?\b(\d{1,2}):(\d{2})\b", text)
    if clock:
        return (int(clock.group(1)), int(clock.group(2))), None, [clock.group(0)]
    bare = re.search(
        r"\b(?:в|к)\s+(\d{1,2})(?:\s*час(?:а|ов)?)?\b(?!\s*(?:-?го|\.\d|ноябр|декабр))", text
    )
    if bare and 0 <= int(bare.group(1)) <= 23:
        return (int(bare.group(1)), 0), None, [bare.group(0)]
    for word, hour in DAYPART_DEFAULT.items():
        if re.search(rf"\b{word}\b", text):
            return (hour, 0), None, [word]
    return None, None, []


def _find_duration(text: str) -> tuple[int | None, list[str]]:
    patterns = [
        (r"\bна полтора часа\b", lambda m: 90),
        (r"\bна полчаса\b", lambda m: 30),
        (r"\bна (\d+) час\w*\b", lambda m: 60 * int(m.group(1))),
        (r"\bна час\b", lambda m: 60),
        (r"\bна (\d+) мин\w*\b", lambda m: int(m.group(1))),
    ]
    for pattern, minutes in patterns:
        match = re.search(pattern, text)
        if match:
            return minutes(match), [match.group(0)]
    return None, []


def _find_remind(text: str) -> tuple[timedelta | None, list[str]]:
    match = re.search(r"напомни\w*\s+за\s+(\d+|час|полчаса)\s*(час\w*|мин\w*)?", text)
    if not match:
        return None, []
    amount, unit = match.group(1), match.group(2) or ""
    if amount == "час":
        return timedelta(hours=1), [match.group(0)]
    if amount == "полчаса":
        return timedelta(minutes=30), [match.group(0)]
    value = int(amount)
    delta = timedelta(hours=value) if unit.startswith("час") else timedelta(minutes=value)
    return delta, [match.group(0)]


def _relative_moment(text: str, now: datetime) -> tuple[datetime | None, list[str]]:
    match = re.search(r"\bчерез (\d+|час|полчаса) ?(час\w*|мин\w*)?", text)
    if not match or re.search(r"\bчерез \d+ (?:дн|день)", text):
        return None, []
    amount, unit = match.group(1), match.group(2) or ""
    if amount == "час":
        delta = timedelta(hours=1)
    elif amount == "полчаса":
        delta = timedelta(minutes=30)
    elif unit.startswith("мин"):
        delta = timedelta(minutes=int(amount))
    else:
        delta = timedelta(hours=int(amount))
    return now + delta, [match.group(0)]


def _title(text: str, found: list[str]) -> str:
    for expr in sorted(found, key=len, reverse=True):
        text = text.replace(expr, " ")
    for tz in _EXPLICIT_TZ:
        text = text.replace(tz, " ")
    if ":" in text and text.rsplit(":", 1)[1].strip(" ,.!"):
        text = text.rsplit(":", 1)[1]  # «создай задачу: отправить отчёт»
    # Название берётся из первого куска, в котором осталось что-то кроме служебных слов.
    for segment in re.split(r"[,.!?;\n—–]|\bчтобы?\b|\bчтоб\b|\bа то\b|\bвот бы\b", text):
        segment = _FILLER.sub(" ", segment)
        segment = re.sub(r"[^\w\s-]", " ", segment)
        segment = re.sub(r"\s+", " ", segment).strip(" -")
        if segment:
            return segment[:1].upper() + segment[1:]
    return ""


def predict(example: dict) -> dict:
    """Предсказание в формате эталона: исход, элементы плана, недостающие данные."""
    now = _now(example)
    text = normalize(example["text"])
    result = {"outcome": "clarify", "items": [], "missing": [], "answer_window": None}

    if UNSUPPORTED.search(text):
        return {**result, "outcome": "unsupported"}
    day, day_expr = _find_day(text, now.date())
    if QUESTION.search(text) and not CALENDAR_CHANGE.search(text):
        day = day or now.date()
        start = datetime.combine(day, datetime.min.time(), tzinfo=now.tzinfo)
        window = {"start": start.isoformat(), "end": (start + timedelta(days=1)).isoformat()}
        return {**result, "outcome": "answer", "answer_window": window}
    if CALENDAR_CHANGE.search(text):
        return {**result, "missing": ["target"]}

    tz_name = next((tz for key, tz in _EXPLICIT_TZ.items() if key in text), example["timezone"])
    tz = ZoneInfo(tz_name)
    start_hm, end_hm, time_expr = _find_time(text)
    duration, dur_expr = _find_duration(text)
    remind, remind_expr = _find_remind(text)
    relative, rel_expr = _relative_moment(text, now)
    found = day_expr + time_expr + dur_expr + remind_expr + rel_expr
    title = _title(text, found)
    if not title or VAGUE_TITLE.fullmatch(title.lower()):
        return {**result, "missing": ["title"]}

    is_reminder = bool(REMINDER.search(text) and not remind) or bool(
        DONT_FORGET.search(text) and not EVENT_NOUNS.search(text)
    )
    if relative is not None:
        moment = relative.astimezone(tz)
    elif start_hm is not None:
        if not (0 <= start_hm[0] <= 23 and 0 <= start_hm[1] <= 59):
            return {**result, "missing": ["start"]}  # невозможное время уточняется
        base = day or now.date()
        moment = datetime(base.year, base.month, base.day, *start_hm, tzinfo=tz)
        if moment < now:
            return {**result, "missing": ["start"]}  # время в прошлом уточняется
    else:
        moment = None
    if end_hm is not None and not (0 <= end_hm[0] <= 23 and 0 <= end_hm[1] <= 59):
        end_hm = None

    if moment is not None and is_reminder:
        item = {
            "op": "create", "type": "reminder", "title": title, "start": moment.isoformat(),
            "end": None, "remind": None, "target": None,
        }  # fmt: skip
    elif moment is not None:
        if end_hm is not None:
            end = moment.replace(hour=end_hm[0], minute=end_hm[1])
        else:
            end = moment + timedelta(minutes=duration or DEFAULT_EVENT_MINUTES)
        item = {"op": "create", "type": "event", "title": title, "start": moment.isoformat(),
                "end": end.isoformat(), "remind": (moment - remind).isoformat() if remind else None,
                "target": None}  # fmt: skip
    elif (day is not None and not EVENT_NOUNS.search(text)) or (
        day is not None and TASK_HINT.search(text)
    ):
        item = {"op": "create", "type": "task", "title": title, "start": day.isoformat(),
                "end": None, "remind": None, "target": None}  # fmt: skip
    else:
        return {**result, "missing": ["start"]}
    item["span"] = None
    return {**result, "outcome": "plan", "items": [item]}
