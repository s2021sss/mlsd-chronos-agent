"""Предобработка текста для бейзлайна на правилах (раздел 2.3, «Этап 2»).

Текст приводится к нижнему регистру, числительные заменяются цифрами, сокращения дней недели
раскрываются. Время суток («в пять вечера», «в 10 часов вечера») переводится в формат ЧЧ:ММ,
потому что `dateparser` время теряет (вывод раздела 5 EDA).
"""

from __future__ import annotations

import re

_UNITS = {
    "ноль": 0, "один": 1, "одна": 1, "одного": 1, "одной": 1, "одну": 1,
    "два": 2, "две": 2, "двух": 2, "три": 3, "трех": 3, "четыре": 4, "четырех": 4,
    "пять": 5, "пяти": 5, "шесть": 6, "шести": 6, "семь": 7, "семи": 7,
    "восемь": 8, "восьми": 8, "девять": 9, "девяти": 9, "десять": 10, "десяти": 10,
    "одиннадцать": 11, "одиннадцати": 11, "двенадцать": 12, "двенадцати": 12,
    "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16,
    "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
}  # fmt: skip
_TENS = {"двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50}
_ORDINALS = {
    "первое": 1, "первого": 1, "второе": 2, "второго": 2, "третье": 3, "третьего": 3,
    "четвертое": 4, "четвертого": 4, "пятое": 5, "пятого": 5, "шестое": 6, "шестого": 6,
    "седьмое": 7, "седьмого": 7, "восьмое": 8, "восьмого": 8, "девятое": 9, "девятого": 9,
    "десятое": 10, "десятого": 10, "одиннадцатое": 11, "одиннадцатого": 11,
    "двенадцатое": 12, "двенадцатого": 12, "тринадцатое": 13, "тринадцатого": 13,
    "четырнадцатое": 14, "четырнадцатого": 14, "пятнадцатое": 15, "пятнадцатого": 15,
    "шестнадцатое": 16, "шестнадцатого": 16, "семнадцатое": 17, "семнадцатого": 17,
    "восемнадцатое": 18, "восемнадцатого": 18, "девятнадцатое": 19, "девятнадцатого": 19,
    "двадцатое": 20, "двадцатого": 20, "тридцатое": 30, "тридцатого": 30,
}  # fmt: skip
_WEEKDAY_ABBR = {
    "пн": "понедельник", "вт": "вторник", "ср": "среду", "чт": "четверг",
    "пт": "пятницу", "сб": "субботу", "вс": "воскресенье",
}  # fmt: skip
_DAYPART_HOUR = {"утра": 0, "дня": 12, "вечера": 12, "ночи": 0}


def _numbers_to_digits(text: str) -> str:
    def compound(match: re.Match) -> str:
        tens, unit = match.group(1), match.group(2)
        if unit in _ORDINALS:
            return str(_TENS.get(tens, 0) + _ORDINALS[unit])
        return str(_TENS[tens] + _UNITS.get(unit, 0))

    tens = "|".join(_TENS)
    units = "|".join(sorted({*_UNITS, *_ORDINALS}, key=len, reverse=True))
    text = re.sub(rf"\b({tens})\s+({units})\b", compound, text)
    text = re.sub(rf"\b({tens})\b", lambda m: str(_TENS[m.group(1)]), text)
    text = re.sub(
        rf"\b({'|'.join(sorted(_ORDINALS, key=len, reverse=True))})\b",
        lambda m: str(_ORDINALS[m.group(1)]),
        text,
    )
    return re.sub(
        rf"\b({'|'.join(sorted(_UNITS, key=len, reverse=True))})\b",
        lambda m: str(_UNITS[m.group(1)]),
        text,
    )


def _clock(text: str) -> str:
    """«в 5 вечера», «в 10 часов вечера», «к 9 утра», «в час дня» превращаются в ЧЧ:ММ."""

    def to_clock(match: re.Match) -> str:
        prep, hour, minute, part = (
            match.group(1),
            int(match.group(2)),
            match.group(3),
            match.group(4),
        )
        if part and hour < 12:
            hour += _DAYPART_HOUR[part]
        if part == "ночи" and hour == 12:
            hour = 0
        return f"{prep} {hour:02d}:{int(minute or 0):02d}"

    text = re.sub(r"\bв час(?= (?:\d{2} )?(?:дня|ночи)\b)", "в 1", text)
    # «в 9 30 вечера», «в 12 30» записываются через двоеточие
    text = re.sub(r"\b(в|к|с|до)\s+(\d{1,2})\s+(\d{2})\b", r"\1 \2:\3", text)
    text = re.sub(r"\bв полдень\b", "в 12:00", text)
    text = re.sub(r"\bв полночь\b", "в 00:00", text)
    return re.sub(
        r"\b(в|к|с|до)\s+(\d{1,2})(?:[:.](\d{2}))?\s*(?:час(?:а|ов)?\s*)?(утра|дня|вечера|ночи)\b",
        to_clock,
        text,
    )


def normalize(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[«»\"“”]", " ", text)
    text = _numbers_to_digits(text)
    text = re.sub(rf"\b({'|'.join(_WEEKDAY_ABBR)})\b\.?", lambda m: _WEEKDAY_ABBR[m.group(1)], text)
    text = re.sub(r"\bдр\b", "день рождения", text)
    text = _clock(text)
    return re.sub(r"[ \t]+", " ", text).strip()
