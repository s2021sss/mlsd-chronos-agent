"""Решения пользователя по элементам плана для онлайн-метрик пилота."""

from __future__ import annotations

from service_helpers import TIMEZONE

from chronos_agent.service.pilot_metrics import element_decisions, element_rates
from chronos_agent.service.storage import PlanRecord

MEETING = {
    "op": "create",
    "type": "event",
    "title": "Созвон",
    "start": "2026-11-11T15:00:00+03:00",
    "end": "2026-11-11T16:00:00+03:00",
}
TASK = {"op": "create", "type": "task", "title": "Купить хлеб", "start": "2026-11-11"}
MOVED_MEETING = {
    **MEETING,
    "start": "2026-11-11T17:00:00+03:00",
    "end": "2026-11-11T18:00:00+03:00",
}
FOREIGN_MOVE = {"op": "update", "type": "event", "title": "Планёрка", "target": "boss"}


def plan(
    plan_id: str,
    items: list[dict],
    status: str,
    approved_items: list[dict] | None,
    previous_plan_id: str | None,
) -> PlanRecord:
    return PlanRecord(
        plan_id=plan_id,
        user_id=7,
        text="текст",
        timezone=TIMEZONE,
        received_at="2026-11-10T07:00:00+00:00",
        calendar_snapshot=[],
        prediction={"outcome": "plan", "items": items},
        outcome="plan",
        status=status,
        approved_items=approved_items,
        previous_plan_id=previous_plan_id,
    )


def test_confirmed_plan_accepts_items_and_move_button_counts_as_edit() -> None:
    plans = [plan("p1", [MEETING, TASK], "done", [MOVED_MEETING, TASK], None)]

    assert element_decisions(plans) == {"accepted": 1, "edited": 1}


def test_cancelled_plan_cancels_every_item() -> None:
    plans = [plan("p1", [MEETING, TASK], "cancelled", None, None)]

    assert element_decisions(plans) == {"cancelled": 2}


def test_edit_counts_only_changed_items_once() -> None:
    plans = [
        plan("p1", [MEETING, TASK], "edited", None, None),
        plan("p2", [MOVED_MEETING, TASK], "done", None, "p1"),
    ]

    decisions = element_decisions(plans)

    assert decisions == {"edited": 1, "accepted": 1}
    assert element_rates(decisions)["edit_rate"] == 0.5


def test_edit_without_follow_up_edits_every_item() -> None:
    plans = [plan("p1", [MEETING, TASK], "edited", None, None)]

    assert element_decisions(plans) == {"edited": 2}


def test_undecided_and_hidden_items_are_not_counted() -> None:
    plans = [
        plan("p1", [MEETING], "superseded", None, None),
        plan("p2", [MEETING], "pending", None, None),
        plan("p3", [FOREIGN_MOVE, TASK], "done", [TASK], None),
    ]

    decisions = element_decisions(plans)

    assert decisions == {"accepted": 1}
    assert element_rates(decisions)["acceptance_rate"] == 1.0


def test_rates_are_empty_without_decisions() -> None:
    assert element_rates(element_decisions([]))["acceptance_rate"] is None
