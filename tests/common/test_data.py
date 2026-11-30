from chronos_agent.common.data import is_list, load_examples, needs_calendar, select
from chronos_agent.common.evaluate import cost_summary, slice_names
from chronos_agent.common.prompting import user_header
from chronos_agent.common.timeutil import parse_day, parse_moment


def example(ops=("create",), tags=(), missing=()):
    items = [{"op": op} for op in ops]
    return {"items": items, "tags": list(tags), "missing": list(missing)}


def test_needs_calendar():
    assert not needs_calendar(example())
    assert needs_calendar(example(ops=("update",)))
    assert needs_calendar(example(ops=("create", "complete")))
    assert needs_calendar(example(ops=(), tags=("ambiguous_target",)))
    assert needs_calendar(example(ops=(), missing=("target",)))
    assert not needs_calendar(example(ops=(), missing=("start",)))


def test_is_list():
    assert not is_list(example())
    assert is_list(example(ops=("create", "create")))
    assert is_list(example(ops=(), tags=("list",)))


def test_test_scopes_sizes():
    """Размеры подмножеств test, на которых сравниваются конфигурации в reports/models.md."""
    test = load_examples("test")
    sizes = {scope: len(select(test, scope)) for scope in
             ("all", "single", "no_calendar", "single_no_calendar")}  # fmt: skip
    assert sizes == {"all": 231, "single": 171, "no_calendar": 199, "single_no_calendar": 139}


def test_ids_unique_and_splits_do_not_overlap():
    examples = load_examples()
    assert len({ex["id"] for ex in examples}) == len(examples)
    assert {ex["split"] for ex in examples} == {"dev", "test"}
    dev, test = ({ex["id"] for ex in load_examples(s)} for s in ("dev", "test"))
    assert not dev & test


def test_parse_moment_naive_time_is_user_time():
    moment = parse_moment("2026-11-11T10:00:30", "Europe/Moscow")
    assert moment.isoformat() == "2026-11-11T07:00:00+00:00"
    assert parse_moment("завтра", "Europe/Moscow") is None
    assert parse_moment(None, "Europe/Moscow") is None


def test_parse_day_in_user_timezone():
    # 23:30 по UTC 11 ноября это уже 12 ноября в Москве.
    assert str(parse_day("2026-11-11T23:30:00+00:00", "Europe/Moscow")) == "2026-11-12"
    assert str(parse_day("2026-11-13", "Europe/Moscow")) == "2026-11-13"


def test_user_header_uses_user_timezone_and_weekday():
    ex = {"now": "2026-11-10T22:30:00+00:00", "timezone": "Europe/Moscow"}
    assert user_header(ex).startswith("Сейчас: 2026-11-11 01:30, среда.")


def test_slice_names():
    ex = {"source": "synthetic", "outcome": "plan", "items": [{"op": "update"}],
          "tags": ["move", "voice_style", "unknown_tag"]}  # fmt: skip
    assert slice_names(ex) == ["source:synthetic", "outcome:plan", "size:single",
                               "style:voice", "tag:move"]  # fmt: skip


def test_cost_summary():
    preds = [{"trace": {"latency": float(i), "prompt_tokens": 100, "completion_tokens": 10,
                        "attempts": 2 if i == 1 else 1}} for i in range(1, 21)]  # fmt: skip
    cost = cost_summary([*preds, {"trace": None}])
    assert cost["latency_p95"] == 19.0
    assert cost["latency_mean"] == 10.5
    assert cost["retry_share"] == 0.05
    assert cost_summary([{"id": "x"}]) is None
