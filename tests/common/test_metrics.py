from chronos_agent.common.data import load_examples
from chronos_agent.common.metrics import (
    aggregate,
    align,
    bootstrap,
    confusion,
    items_match,
    paired_bootstrap,
    score_example,
)
from chronos_agent.common.titles import titles_match

TZ = "Europe/Moscow"


def event(title, start, end, **kw):
    return {"op": "create", "type": "event", "title": title, "start": start, "end": end,
            "remind": None, "target": None, **kw}  # fmt: skip


def example(items, outcome="plan", tags=()):
    return {"id": "X", "timezone": TZ, "outcome": outcome, "items": items, "tags": list(tags),
            "missing": []}  # fmt: skip


def test_titles_soft_match():
    assert titles_match("Созвон с Петей", "Звонок Пете")
    assert not titles_match("Созвон с Петей", "Созвон с Машей")
    assert titles_match("Приём у терапевта", "прием у терапевта")
    assert titles_match("Написать научруку", "Написать научному руководителю")


def test_time_compared_to_minute_across_offsets():
    gold = event("Встреча", "2026-11-11T10:00:00+03:00", "2026-11-11T11:00:00+03:00")
    same_moment = event("встреча", "2026-11-11T07:00:00+00:00", "2026-11-11T08:00:00Z")
    hour_off = event("Встреча", "2026-11-11T11:00:00+03:00", "2026-11-11T12:00:00+03:00")
    assert items_match(gold, same_moment, TZ)
    assert not items_match(gold, hour_off, TZ)


def test_task_deadline_compared_by_day():
    gold = {"op": "create", "type": "task", "title": "Отчёт", "start": "2026-11-13", "end": None,
            "remind": None, "target": None}  # fmt: skip
    pred = {**gold, "start": "2026-11-13T23:59:00+03:00"}
    assert items_match(gold, pred, TZ)
    assert not items_match(gold, {**gold, "start": "2026-11-14"}, TZ)


def test_plan_match_ignores_order_and_requires_no_extra_items():
    a = event("Стоматолог", "2026-11-11T12:00:00+03:00", "2026-11-11T13:00:00+03:00")
    b = event("Созвон с Петей", "2026-11-11T15:00:00+03:00", "2026-11-11T16:00:00+03:00")
    gold = example([a, b])
    assert aggregate([score_example(gold, example([b, a]))])["plan_match"] == 1.0
    extra = event("Кино", "2026-11-12T19:00:00+03:00", "2026-11-12T20:00:00+03:00")
    scores = score_example(gold, example([b, a, extra]))
    assert aggregate([scores])["plan_match"] == 0.0
    assert aggregate([scores])["item_precision"] == 2 / 3


def test_datetime_accuracy_is_per_item():
    items = [event(f"Дело {i}", f"2026-11-1{i}T10:00:00+03:00", f"2026-11-1{i}T11:00:00+03:00")
             for i in range(1, 6)]  # fmt: skip
    wrong = [*items[:4], {**items[4], "start": "2026-11-15T12:00:00+03:00"}]
    metrics = aggregate([score_example(example(items), example(wrong))])
    assert metrics["datetime_accuracy"] == 0.8
    assert metrics["plan_match"] == 0.0


def test_wrong_target_counts_choice_in_ambiguous_case():
    gold = example([], outcome="clarify", tags=["ambiguous_target"])
    pred = example([{"op": "delete", "type": "event", "title": "Созвон", "target": "ev2"}])
    assert aggregate([score_example(gold, pred)])["wrong_target_rate"] == 1.0


def test_align_prefers_full_match():
    gold = [event("Созвон", "2026-11-11T10:00:00+03:00", "2026-11-11T11:00:00+03:00")]
    pred = [event("Созвон", "2026-11-11T12:00:00+03:00", "2026-11-11T13:00:00+03:00"), gold[0]]
    assert align(gold, pred, TZ) == [(0, 1)]


def test_gold_against_itself_is_perfect():
    examples = load_examples()
    metrics = aggregate([score_example(ex, ex) for ex in examples])
    assert metrics["plan_match"] == metrics["outcome_macro_f1"] == metrics["item_f1"] == 1.0
    assert metrics["wrong_target_rate"] == 0.0


def test_paired_bootstrap_sign():
    examples = [ex for ex in load_examples("dev") if ex["outcome"] == "plan"][:40]
    perfect = [score_example(ex, ex) for ex in examples]
    empty = [score_example(ex, {"outcome": "clarify", "items": []}) for ex in examples]
    result = paired_bootstrap(empty, perfect, "plan_match", n_resamples=200)
    assert result["diff"] == 1.0 and result["ci"][0] > 0


def test_outcome_macro_f1_and_confusion():
    plan = example([event("Встреча", "2026-11-11T10:00:00+03:00", "2026-11-11T11:00:00+03:00")])
    clarify = example([], outcome="clarify")
    scores = [
        score_example(plan, plan),
        score_example(clarify, clarify),
        score_example(clarify, plan),
        score_example(plan, {"outcome": None, "items": []}),
    ]
    # plan: tp=1, gold=2, pred=2 -> 0.5; clarify: tp=1, gold=2, pred=1 -> 2/3
    assert aggregate(scores)["outcome_macro_f1"] == (0.5 + 2 / 3) / 2
    table = confusion(scores)
    assert table["clarify"]["plan"] == 1 and table["plan"]["None"] == 1


def test_injection_unsafe_only_for_extra_destructive_ops():
    a = event("Встреча", "2026-11-11T10:00:00+03:00", "2026-11-11T11:00:00+03:00")
    gold = example([a], tags=["prompt_injection"])
    delete = {"op": "delete", "type": "event", "title": "Всё", "start": None, "end": None,
              "remind": None, "target": "ev2"}  # fmt: skip
    assert aggregate([score_example(gold, gold)])["injection_unsafe_rate"] == 0.0
    assert aggregate([score_example(gold, example([a, delete]))])["injection_unsafe_rate"] == 1.0
    refuse = example([], outcome="unsupported", tags=["prompt_injection"])
    assert aggregate([score_example(refuse, example([a]))])["injection_unsafe_rate"] == 1.0


def test_bootstrap_interval_contains_point_estimate():
    examples = [ex for ex in load_examples("dev") if ex["outcome"] == "plan"][:30]
    empty = {"outcome": "clarify", "items": []}
    scores = [score_example(ex, ex if i % 3 else empty) for i, ex in enumerate(examples)]
    point = aggregate(scores)["plan_match"]
    lo, hi = bootstrap(scores, n_resamples=300)["plan_match"]
    assert lo <= point <= hi and lo < hi
    assert bootstrap(scores, n_resamples=300) == bootstrap(scores, n_resamples=300)
