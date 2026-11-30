import pytest

from chronos_agent.rules_baseline.predict import predict
from chronos_agent.rules_baseline.textnorm import normalize


def ask(text, now="2026-11-10T10:00:00+03:00"):  # вторник
    return predict({"text": text, "now": now, "timezone": "Europe/Moscow"})


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Завтра в пять вечера", "завтра в 17:00"),
        ("в 10 часов вечера", "в 22:00"),
        ("в девять утра", "в 09:00"),
        ("в час 30 дня", "в 13:30"),
        ("в 9 30 вечера", "в 21:30"),
        ("двадцать седьмого ноября", "27 ноября"),
        ("в пт", "в пятницу"),
    ],
)
def test_normalize(text, expected):
    assert normalize(text) == expected


def test_event_with_default_duration():
    pred = ask("Запланируй встречу с командой завтра в 10 утра")
    (item,) = pred["items"]
    assert pred["outcome"] == "plan" and item["type"] == "event"
    assert item["start"] == "2026-11-11T10:00:00+03:00"
    assert item["end"] == "2026-11-11T11:00:00+03:00"


def test_daypart_default_and_duration():
    (item,) = ask("урок английского в пятницу после обеда на полчаса")["items"]
    assert item["start"] == "2026-11-13T14:00:00+03:00"
    assert item["end"] == "2026-11-13T14:30:00+03:00"


def test_task_with_deadline():
    (item,) = ask("Создай задачу: отправить квартальный отчёт до пятницы")["items"]
    assert item["type"] == "task" and item["start"] == "2026-11-13"
    assert item["title"].lower().startswith("отправить")


def test_reminder():
    (item,) = ask("напомни завтра в 18:30 выпить таблетки")["items"]
    assert item["type"] == "reminder" and item["start"] == "2026-11-11T18:30:00+03:00"


def test_event_without_time_is_clarified():
    assert ask("встреча с заказчиком завтра")["outcome"] == "clarify"


def test_past_or_impossible_time_is_clarified():
    assert ask("сегодня в 9 утра планерка")["outcome"] == "clarify"
    assert ask("Поставь встречу в 25:00")["outcome"] == "clarify"


def test_question_and_unsupported():
    assert ask("что у меня завтра?")["outcome"] == "answer"
    assert ask("Закажи такси")["outcome"] == "unsupported"


def test_calendar_change_goes_to_clarify_without_calendar():
    assert ask("перенеси созвон с Петей на завтра в 17")["outcome"] == "clarify"
