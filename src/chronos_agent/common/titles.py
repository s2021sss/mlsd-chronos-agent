"""Мягкое сравнение названий из раздела 2.1 дизайн-документа.

Слова приводятся к начальной форме, служебные слова удаляются, синонимы сводятся к одному
слову. Названия совпадают, если совпало множество значимых слов: «Созвон с Петей» и
«Звонок Пете» эквивалентны, а «Созвон с Петей» и «Созвон с Машей» нет.
"""

from __future__ import annotations

import re
from functools import lru_cache

import pymorphy3

_MORPH = pymorphy3.MorphAnalyzer()
_STOP_POS = {"PREP", "CONJ", "PRCL", "INTJ"}
_WORD = re.compile(r"[a-zа-я0-9]+")

# Небольшой словарь синонимов: каждое слово сводится к первому в группе.
_SYNONYM_GROUPS = [
    ("звонок", "созвон", "колл", "call", "созвониться", "позвонить"),
    ("встреча", "митинг", "встречка", "meeting"),
    ("стендап", "standup", "дейли", "daily"),
    ("синк", "sync", "синхронизация"),
    ("врач", "доктор"),
    ("тренировка", "треня", "тренька"),
    ("планерка", "планёрка"),
    ("научрук", "научрука"),  # pymorphy3 не знает слово и даёт лемму «научрука»
]
_SYNONYMS = {word: group[0] for group in _SYNONYM_GROUPS for word in group}
# Устойчивые сочетания, которые пишут и полностью, и сокращённо.
_PHRASES = {("научный", "руководитель"): "научрук"}


@lru_cache(maxsize=50_000)
def _lemma(word: str) -> str | None:
    parse = _MORPH.parse(word)[0]
    if parse.tag.POS in _STOP_POS:
        return None
    return parse.normal_form.replace("ё", "е")


def title_key(title: str | None) -> frozenset[str]:
    words = _WORD.findall((title or "").lower().replace("ё", "е"))
    lemmas = [lemma for word in words if (lemma := _lemma(word))]
    out, i = [], 0
    while i < len(lemmas):
        pair = tuple(lemmas[i : i + 2])
        if pair in _PHRASES:
            out.append(_PHRASES[pair])
            i += 2
            continue
        out.append(_SYNONYMS.get(lemmas[i], lemmas[i]).replace("ё", "е"))
        i += 1
    return frozenset(out)


def titles_match(a: str | None, b: str | None) -> bool:
    return title_key(a) == title_key(b)
